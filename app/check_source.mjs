import dns from "node:dns";
import https from "node:https";
import { createHash } from "node:crypto";
import ipaddr from "ipaddr.js";
import { pathToFileURL } from "node:url";
import { load } from "cheerio";
import Parser from "rss-parser";

const parser = new Parser();
const MAX_REDIRECTS = 5;
const MAX_RESPONSE_BYTES = 5 * 1024 * 1024;
const FETCH_TIMEOUT_MS = 20000;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);
const NOISE_SELECTOR = [
  "script",
  "style",
  "nav",
  "header",
  "footer",
  "aside",
  "noscript",
  "iframe",
  "svg",
  "time",
  '[class*="advert"]',
  '[id*="advert"]',
  '[class*="cookie"]',
  '[id*="cookie"]',
  '[class*="social"]',
  '[class*="share"]',
  '[class*="date"]',
  '[id*="date"]',
].join(", ");

function isPublicAddress(address) {
  try {
    return ipaddr.process(address).range() === "unicast";
  } catch {
    return false;
  }
}

function assertAllowedUrl(value) {
  const parsedUrl = new URL(value);
  const hostname = parsedUrl.hostname.replace(/^\[|\]$/g, "");
  if (
    parsedUrl.protocol !== "https:"
    || parsedUrl.username
    || parsedUrl.password
    || (parsedUrl.port && parsedUrl.port !== "443")
  ) {
    throw new Error("Only public HTTPS source URLs on port 443 are supported.");
  }
  if (ipaddr.isValid(hostname) && !isPublicAddress(hostname)) {
    throw new Error("Private and local network addresses are not allowed.");
  }
  return parsedUrl;
}

function normalizeText(value) {
  return value.normalize("NFKC")
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+/g, " ").trim())
    .filter(Boolean)
    .join("\n");
}

function createResult(url, kind, cleanText, feedUrl = null, items = []) {
  if (!cleanText) {
    throw new Error("The page did not contain readable content.");
  }
  return {
    url,
    kind,
    feed_url: feedUrl,
    clean_text: cleanText,
    hash: createHash("sha256").update(cleanText, "utf8").digest("hex"),
    items,
  };
}

function lookupPublicAddress(hostname, options, callback) {
  dns.lookup(hostname, { all: true, verbatim: true }, (error, addresses) => {
    if (error) {
      callback(error);
      return;
    }
    if (
      !addresses.length
      || addresses.some(({ address }) => !isPublicAddress(address))
    ) {
      callback(new Error("Source host must resolve only to public IP addresses."));
      return;
    }
    if (options.all) {
      callback(null, addresses);
    } else {
      callback(null, addresses[0].address, addresses[0].family);
    }
  });
}

function requestHttps(url) {
  return new Promise((resolve, reject) => {
    const request = https.request(
      url,
      {
        headers: {
          Accept: "text/html, application/rss+xml, application/atom+xml, application/xml, text/xml",
          "Accept-Encoding": "identity",
          "User-Agent": "TopicTracker/1.0",
        },
        lookup: lookupPublicAddress,
        timeout: FETCH_TIMEOUT_MS,
      },
      (response) => {
        const chunks = [];
        let responseBytes = 0;
        response.on("data", (chunk) => {
          responseBytes += chunk.length;
          if (responseBytes > MAX_RESPONSE_BYTES) {
            request.destroy(new Error("Page response exceeded the 5 MB limit."));
            return;
          }
          chunks.push(chunk);
        });
        response.on("error", reject);
        response.on("end", () => {
          const status = response.statusCode ?? 0;
          resolve({
            response: {
              url: url.href,
              status,
              ok: status >= 200 && status < 300,
              headers: {
                get(name) {
                  const value = response.headers[name.toLowerCase()];
                  return Array.isArray(value) ? value.join(", ") : value ?? null;
                },
              },
            },
            text: Buffer.concat(chunks).toString("utf8"),
          });
        });
      },
    );
    request.on("timeout", () => request.destroy(new Error("Page fetch timed out.")));
    request.on("error", reject);
    request.end();
  });
}

async function safeFetch(value) {
  let url = assertAllowedUrl(value);
  for (let redirects = 0; ; redirects += 1) {
    const result = await requestHttps(url);
    const status = result.response.status;
    const location = result.response.headers.get("location");
    if (!REDIRECT_STATUSES.has(status) || !location) {
      return result;
    }
    if (redirects >= MAX_REDIRECTS) {
      throw new Error("Page redirected too many times.");
    }
    url = assertAllowedUrl(new URL(location, url).href);
  }
}

async function fetchText(url, fetcher = safeFetch) {
  const { response, text } = await fetcher(url);
  if (!response.ok) {
    throw new Error(`Page returned HTTP ${response.status}.`);
  }
  assertAllowedUrl(response.url);
  return { response, text };
}

function discoverFeedUrls(response, html, pageUrl) {
  const feedUrls = [];
  const linkHeader = response.headers.get("link") ?? "";
  for (const match of linkHeader.matchAll(/<([^>]+)>;\s*rel="?alternate"?[^,]*;\s*type="?application\/(?:rss\+xml|atom\+xml|xml)"?/gi)) {
    feedUrls.push(match[1]);
  }

  const $ = load(html);
  $('link[rel~="alternate"][type]').each((_, element) => {
    const type = ($(element).attr("type") ?? "").toLowerCase();
    const href = $(element).attr("href");
    if (href && /rss|atom|xml/.test(type)) {
      feedUrls.push(new URL(href, pageUrl).href);
    }
  });

  return [...new Set(feedUrls)].filter((url) => {
    try {
      assertAllowedUrl(url);
      return true;
    } catch {
      return false;
    }
  });
}

async function readFeed(feedUrl, pageUrl, fetcher) {
  try {
    const { text } = await fetchText(feedUrl, fetcher);
    const feed = await parser.parseString(text);
    const items = (feed.items ?? []).map((item) => ({
      title: normalizeText(item.title ?? ""),
      link: item.link ? new URL(item.link, feedUrl).href : pageUrl,
      content: normalizeText(item.contentSnippet ?? item.content ?? item.summary ?? ""),
    })).filter((item) => item.title || item.content);
    if (!items.length) {
      return null;
    }
    const cleanText = items
      .map((item) => [item.title, item.link, item.content].filter(Boolean).join("\n"))
      .join("\n");
    return createResult(pageUrl, "rss", cleanText, feedUrl, items);
  } catch (error) {
    console.warn(`Could not read advertised feed ${feedUrl}: ${error.message}`);
    return null;
  }
}

export async function checkSource(url, fetcher = safeFetch) {
  assertAllowedUrl(url);
  const { response, text: html } = await fetchText(url, fetcher);
  const finalUrl = response.url;

  for (const feedUrl of discoverFeedUrls(response, html, finalUrl)) {
    const result = await readFeed(feedUrl, finalUrl, fetcher);
    if (result) {
      return result;
    }
  }

  const $ = load(html);
  $(NOISE_SELECTOR).remove();
  for (const element of $("*").toArray()) {
    const classAndId = `${$(element).attr("class") ?? ""} ${$(element).attr("id") ?? ""}`.toLowerCase();
    if (/\b(ad|ads|banner|breadcrumb|pagination|related|toolbar)\b/.test(classAndId)) {
      $(element).remove();
    }
  }
  const content = $("main").first().length
    ? $("main").first()
    : $("article").first().length
      ? $("article").first()
      : $('[role="main"]').first().length
        ? $('[role="main"]').first()
        : $("body");
  const blocks = content.find("h1, h2, h3, p, li").toArray()
    .map((element) => normalizeText($(element).text()))
    .filter(Boolean);
  const uniqueBlocks = [...new Set(blocks)];
  const cleanText = uniqueBlocks.length
    ? uniqueBlocks.join("\n")
    : normalizeText(content.text());
  return createResult(finalUrl, "html", cleanText);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const result = await checkSource(process.argv[2]);
    process.stdout.write(`${JSON.stringify(result)}\n`);
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  }
}
