import test from "node:test";
import assert from "node:assert/strict";

import { checkSource } from "../app/check_source.mjs";

const pageUrl = "https://erasmus-plus.ec.europa.eu/opportunities/individuals/students/erasmus-mundus-joint-masters";

function mockResponse(url, body, contentType) {
  return {
    response: {
      url,
      status: 200,
      ok: true,
      headers: new Headers({ "content-type": contentType }),
    },
    text: body,
  };
}

test("HTML extraction removes navigation, date, and advertisement noise", async () => {
  const fetcher = async (url) => mockResponse(
    String(url),
    `<!doctype html>
      <nav>Navigation noise</nav>
      <main>
        <h1>Scholarship updates</h1>
        <p>Applications are open.</p>
        <p class="publication-date">Updated yesterday</p>
        <div class="advertisement">Ad noise</div>
        <script>Script noise</script>
      </main>`,
    "text/html",
  );
  const first = await checkSource(pageUrl, fetcher);
  const second = await checkSource(pageUrl, fetcher);
  assert.equal(first.kind, "html");
  assert.match(first.clean_text, /Scholarship updates/);
  assert.match(first.clean_text, /Applications are open/);
  assert.doesNotMatch(first.clean_text, /Navigation noise|Updated yesterday|Ad noise|Script noise/);
  assert.equal(first.hash, second.hash);
});

test("an advertised RSS feed is used before scraping page text", async () => {
  const feedUrl = "https://feeds.example.org/news/feed.xml";
  const fetcher = async (input) => {
    const url = String(input);
    if (url === pageUrl) {
      return mockResponse(
        url,
        `<link rel="alternate" type="application/rss+xml" href="${feedUrl}"><main>Page fallback</main>`,
        "text/html",
      );
    }
    assert.equal(url, feedUrl);
    return mockResponse(
      url,
      `<?xml version="1.0"?>
        <rss version="2.0"><channel><title>News</title><link>${pageUrl}</link>
          <item><title>New scholarship</title><link>${pageUrl}/new</link>
            <description>Applications open today.</description><pubDate>Mon, 26 Nov 2026 00:00:00 GMT</pubDate>
          </item>
        </channel></rss>`,
      "application/rss+xml",
    );
  };
  const result = await checkSource(pageUrl, fetcher);
  assert.equal(result.kind, "rss");
  assert.equal(result.feed_url, feedUrl);
  assert.equal(result.items.length, 1);
  assert.match(result.clean_text, /New scholarship/);
  assert.doesNotMatch(result.clean_text, /Page fallback|2026/);
});

test("public HTTPS sources outside Erasmus are accepted", async () => {
  const url = "https://example.org/scholarships";
  const result = await checkSource(
    url,
    async (input) => mockResponse(String(input), "<main><p>Open applications.</p></main>", "text/html"),
  );
  assert.equal(result.url, url);
  assert.match(result.clean_text, /Open applications/);
});

test("non-HTTPS and private IP sources are rejected before fetching", async () => {
  let fetchCalled = false;
  const fetcher = async () => {
    fetchCalled = true;
    return mockResponse("https://example.org", "<main>content</main>", "text/html");
  };
  await assert.rejects(
    checkSource("http://example.org/scholarships", fetcher),
    /Only public HTTPS source URLs/,
  );
  await assert.rejects(
    checkSource("https://127.0.0.1/scholarships", fetcher),
    /Private and local network addresses/,
  );
  await assert.rejects(
    checkSource("https://169.254.169.254/latest/meta-data", fetcher),
    /Private and local network addresses/,
  );
  assert.equal(fetchCalled, false);
});

test("hostnames resolving to loopback are blocked before connecting", async () => {
  await assert.rejects(
    checkSource("https://localhost"),
    /Source host must resolve only to public IP addresses/,
  );
});
