import argparse
import asyncio
import difflib
import hashlib
import html
import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import select

from app.db import SessionLocal, engine
from app.mailer import is_email_send_success, send_email
from app.models import Item, Notification, Source, User

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def fetch_source(url: str) -> dict[str, Any]:
    result = subprocess.run(
        ["node", str(PROJECT_ROOT / "app" / "check_source.mjs"), url],
        cwd=PROJECT_ROOT,
        capture_output=True,
        check=False,
        encoding="utf-8",
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Page fetch failed.")
    return json.loads(result.stdout)


def added_lines(previous: str, current: str) -> list[str]:
    diff = difflib.unified_diff(
        previous.splitlines(),
        current.splitlines(),
        fromfile="previous",
        tofile="current",
        lineterm="",
    )
    return [
        line[1:].strip()
        for line in diff
        if line.startswith("+") and not line.startswith("+++")
    ]


def changed_lines(previous: str, current: str) -> list[str]:
    diff = difflib.unified_diff(
        previous.splitlines(),
        current.splitlines(),
        fromfile="previous",
        tofile="current",
        lineterm="",
    )
    return [
        line
        for line in diff
        if (line.startswith("+") and not line.startswith("+++"))
        or (line.startswith("-") and not line.startswith("---"))
    ]


def matching_new_lines(lines: list[str], keywords: str) -> list[str]:
    terms = [term.strip().casefold() for term in keywords.replace("\n", ",").split(",") if term.strip()]
    if not terms:
        return lines
    return [line for line in lines if any(term in line.casefold() for term in terms)]


def make_email(source: Source, lines: list[str]) -> tuple[str, str, str]:
    diff_text = "\n".join(
        line if line.startswith(("+", "-")) else f"+ {line}" for line in lines
    )
    subject = f"Scholarship update: {source.name}"
    text = f"New content was found on {source.name}:\n{source.url}\n\n{diff_text}"
    safe_diff = html.escape(diff_text)
    safe_url = html.escape(source.url, quote=True)
    body = (
        f"<p>New content was found on "
        f'<a href="{safe_url}">{html.escape(source.name)}</a>:</p>'
        f"<pre>{safe_diff}</pre>"
    )
    return subject, body, text


def make_source_error_email(source: Source) -> tuple[str, str, str]:
    reason = source.last_error or "The website could not be reached."
    subject = f"Source unavailable: {source.name}"
    text = (
        f"Sorry, we couldn't access {source.name}.\n"
        f"{source.url}\n\nReason: {reason}\n\n"
        "We'll try again during the next scheduled check."
    )
    body = (
        f"<p>Sorry, we couldn't access "
        f'<a href="{html.escape(source.url, quote=True)}">{html.escape(source.name)}</a>.</p>'
        f"<p><strong>Reason:</strong></p><pre>{html.escape(reason)}</pre>"
        "<p>We'll try again during the next scheduled check.</p>"
    )
    return subject, body, text


async def send_pending_notifications(
    source: Source,
    recipient: str,
    session: Any,
    email_sender: Callable[..., str],
) -> None:
    statement = (
        select(Notification, Item)
        .join(Item, Notification.item_id == Item.id)
        .where(
            Notification.user_id == source.user_id,
            Notification.sent_at.is_(None),
            Item.source_id == source.id,
        )
        .order_by(Notification.id)
    )
    pending = (await session.execute(statement)).all()
    for notification, item in pending:
        subject, body, text = make_email(source, (item.content or "").splitlines())
        result = await asyncio.to_thread(email_sender, recipient, subject, body, text)
        if not is_email_send_success(str(result)):
            return
        notification.sent_at = datetime.now(timezone.utc)
        await session.commit()


async def send_pending_source_error(
    source: Source,
    recipient: str,
    session: Any,
    email_sender: Callable[..., str],
) -> None:
    if not source.last_error or source.last_error_email_sent_at is not None:
        return

    subject, body, text = make_source_error_email(source)
    result = await asyncio.to_thread(email_sender, recipient, subject, body, text)
    if not is_email_send_success(str(result)):
        return
    source.last_error_email_sent_at = datetime.now(timezone.utc)
    await session.commit()


async def check_one_source(
    source: Source,
    recipient: str,
    session: Any,
    fetcher: Callable[[str], dict[str, Any]] = fetch_source,
    email_sender: Callable[..., str] = send_email,
) -> str:
    await send_pending_notifications(source, recipient, session, email_sender)
    await send_pending_source_error(source, recipient, session, email_sender)
    try:
        snapshot = await asyncio.to_thread(fetcher, source.url)
    except Exception as error:
        reason = str(error).strip() or type(error).__name__
        source.last_error = reason if len(reason) <= 2000 else reason[:1997] + "..."
        await session.commit()
        logger.warning("Source %s is inaccessible: %s", source.id, source.last_error)
        await send_pending_source_error(source, recipient, session, email_sender)
        return "source_error"

    source.last_error = None
    source.last_error_email_sent_at = None
    current_hash = snapshot["hash"]
    current_content = snapshot["clean_text"]
    checked_at = datetime.now(timezone.utc)

    if not source.last_hash or source.last_content is None:
        source.last_hash = current_hash
        source.last_content = current_content
        source.last_checked = checked_at
        await session.commit()
        return "baseline"

    if source.last_hash == current_hash:
        source.last_checked = checked_at
        await session.commit()
        return "unchanged"

    new_lines = added_lines(source.last_content, current_content)
    keywords = source.keywords or ""
    has_keywords = any(term.strip() for term in keywords.replace("\n", ",").split(","))
    alert_lines = (
        matching_new_lines(new_lines, keywords)
        if has_keywords
        else changed_lines(source.last_content, current_content)
    )
    if alert_lines:
        item_content = "\n".join(alert_lines)
        fingerprint = hashlib.sha256(item_content.encode("utf-8")).hexdigest()
        existing_item_id = await session.scalar(
            select(Item.id)
            .where(Item.source_id == source.id, Item.fingerprint == fingerprint)
            .limit(1)
        )
        if existing_item_id is not None:
            outcome = "duplicate"
        else:
            item = Item(
                source_id=source.id,
                fingerprint=fingerprint,
                title=f"Update detected: {source.name}",
                link=f"{source.url}#update-{fingerprint}",
                content=item_content,
            )
            session.add(item)
            await session.flush()
            notification = Notification(
                user_id=source.user_id,
                item_id=item.id,
                sent_at=None,
            )
            session.add(notification)
            source.last_hash = current_hash
            source.last_content = current_content
            source.last_checked = checked_at
            await session.commit()
            await send_pending_notifications(source, recipient, session, email_sender)
            return "alerted"
    else:
        outcome = "changed_without_keyword_match"

    source.last_hash = current_hash
    source.last_content = current_content
    source.last_checked = checked_at
    await session.commit()
    return outcome


async def run_checks(user_id: UUID | None = None) -> dict[str, int]:
    counts = {
        "baseline": 0,
        "unchanged": 0,
        "alerted": 0,
        "duplicate": 0,
        "changed_without_keyword_match": 0,
        "source_error": 0,
        "failed": 0,
    }

    async with SessionLocal() as session:
        statement = select(Source, User.email).join(User, Source.user_id == User.id)
        if user_id is not None:
            statement = statement.where(Source.user_id == user_id)
        sources = [
            (source.id, recipient)
            for source, recipient in (await session.execute(statement)).all()
        ]

        for source_id, recipient in sources:
            try:
                source = await session.scalar(select(Source).where(Source.id == source_id))
                if source is None:
                    continue
                outcome = await check_one_source(source, recipient, session)
                counts[outcome] += 1
                logger.info("Checked source %s: %s", source_id, outcome)
            except Exception:
                await session.rollback()
                counts["failed"] += 1
                logger.exception("Could not check source %s", source_id)

    return counts


async def main() -> None:
    parser = argparse.ArgumentParser(description="Check saved scholarship sources for changes.")
    parser.add_argument("--user-id", type=UUID, help="Only check sources belonging to this user.")
    args = parser.parse_args()
    try:
        counts = await run_checks(args.user_id)
        logger.info("Source check summary: %s", counts)
        if counts["failed"]:
            raise SystemExit(1)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(main())
