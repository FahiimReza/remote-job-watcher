#!/usr/bin/env python3
"""Find new entry-level / junior remote jobs and post a digest to Discord.

Jobs are fetched from Remotive and Arbeitnow, filtered locally, and delivered
through a single Discord webhook. Only jobs that were actually delivered (plus
jobs that did not match) are written to ``seen_jobs.json``.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SEEN_FILE = Path("seen_jobs.json")
MAX_SEEN = 1500
MAX_ALERTS_PER_RUN = 15
USER_AGENT = "RemoteJobWatcher/1.0 (personal-undergrad-job-alerts)"
REMOTIVE_URL = "https://remotive.com/api/remote-jobs"
ARBEITNOW_URL = "https://www.arbeitnow.com/api/job-board-api"

REQUEST_TIMEOUT = 30
API_MAX_RETRIES = 3

# Discord limits and presentation
MAX_EMBEDS_PER_MESSAGE = 10
EMBED_TITLE_LIMIT = 256
EMBED_DESCRIPTION_LIMIT = 4096
DISCORD_EMBED_TOTAL_LIMIT = 6000
EMBED_COLOR = 0x5865F2

LEVEL_TERMS = (
    "intern",
    "internship",
    "junior",
    "entry level",
    "entry-level",
    "associate",
    "part-time",
    "part time",
    "freelance",
    "contract",
)

SKILL_GROUPS: dict[str, tuple[str, ...]] = {
    "ML/Data": (
        "fine-tuning",
        "fine tuning",
        "finetuning",
        "lora",
        "qlora",
        "peft",
        "rlhf",
        "dpo",
        "sft",
        "model training",
        "training pipeline",
        "pytorch",
        "tensorflow",
        "hugging face",
        "huggingface",
        "transformers",
        "quantization",
        "evaluation",
        "evals",
        "benchmark",
        "dataset",
        "datasets",
        "data curation",
        "data annotation",
        "data labeling",
        "data labelling",
        "synthetic data",
        "data cleaning",
        "preprocessing",
        "etl",
        "data pipeline",
        "jsonl",
        "parquet",
    ),
    "Full-Stack": (
        "full stack",
        "full-stack",
        "fullstack",
        "next.js",
        "nextjs",
        "react",
        "node.js",
        "nodejs",
        "typescript",
        "javascript",
        "express",
        "fastapi",
        "django",
        "flask",
        "postgresql",
        "postgres",
        "mongodb",
        "graphql",
        "frontend",
        "backend",
    ),
    "Automation": (
        "python",
        "web scraping",
        "scraping",
        "crawler",
        "automation",
        "api integration",
        "rest api",
    ),
    "Audio/AI": (
        "speech-to-text",
        "speech to text",
        "transcription",
        "caption",
        "whisper",
        "llm",
    ),
    "Entry-Tech": (
        "qa",
        "testing",
        "technical support",
    ),
}

GENERIC_TERMS = {"ai", "search", "audio", "bot", "sql"}

EXCLUDE_TITLE_TERMS = (
    "senior",
    "sr",
    "staff",
    "principal",
    "lead",
    "manager",
    "director",
    "architect",
)

BLOCKED_LOCATIONS = (
    "us only",
    "usa only",
    "united states only",
    "uk only",
    "canada only",
    "eu only",
    "europe only",
    "germany only",
    "emea only",
)

# ---------------------------------------------------------------------------
# Compiled helpers / data models
# ---------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"\s+")
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL
)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>|<![^>]*>")
_GENERIC_TERMS_SORTED = tuple(sorted(GENERIC_TERMS))


def _compile_term(term: str) -> re.Pattern[str]:
    """Compile the required word-boundary matcher for a lowercase term."""
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)")


_ALL_TERMS = {
    *LEVEL_TERMS,
    *EXCLUDE_TITLE_TERMS,
    *BLOCKED_LOCATIONS,
    *GENERIC_TERMS,
    *(term for terms in SKILL_GROUPS.values() for term in terms),
}
_TERM_PATTERNS: dict[str, re.Pattern[str]] = {
    term: _compile_term(term) for term in sorted(_ALL_TERMS)
}


@dataclass(frozen=True)
class Job:
    """A normalised job posting from either supported job board."""

    id: str
    title: str
    company: str
    url: str
    location: str
    source: str
    description: str
    tags: tuple[str, ...] = ()
    job_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class MatchResult:
    """A job that passed the local relevance filters."""

    job: Job
    categories: tuple[str, ...]
    matched_skills: tuple[str, ...]
    level_match: str | None
    generic_matches: tuple[str, ...] = ()

    @property
    def primary_category(self) -> str:
        return self.categories[0]


@dataclass(frozen=True)
class DigestResult:
    """Outcome of a Discord delivery attempt."""

    sent_job_ids: tuple[str, ...]
    delivered_all: bool


# ---------------------------------------------------------------------------
# Text helpers and matchers
# ---------------------------------------------------------------------------


def strip_html(raw: Any) -> str:
    """Remove script/style blocks and HTML tags, unescape entities, and tidy space."""
    if raw is None:
        return ""
    text = str(raw)
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _normalise_for_matching(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text.lower()).strip()


def _has_term(normalised_text: str, term: str) -> bool:
    return _TERM_PATTERNS[term].search(normalised_text) is not None


def _matching_terms(normalised_text: str, terms: Iterable[str]) -> list[str]:
    return [term for term in terms if _has_term(normalised_text, term)]


def _is_valid_http_url(url: str) -> bool:
    return url.startswith(("https://", "http://"))


def _as_text_list(value: Any) -> tuple[str, ...]:
    """Normalise an API list/string field into a tuple of non-empty strings."""
    if value is None:
        return ()
    if isinstance(value, str):
        cleaned = value.strip()
        return (cleaned,) if cleaned else ()
    if isinstance(value, (list, tuple)):
        items: list[str] = []
        for entry in value:
            cleaned = str(entry).strip()
            if cleaned:
                items.append(cleaned)
        return tuple(items)
    return ()


def _make_job_id(source: str, raw_id: Any, url: str) -> str:
    identifier = "" if raw_id is None else str(raw_id).strip()
    return f"{source}:{identifier or url}"


def match_job(job: Job) -> MatchResult | None:
    """Apply exclusion, skill, and level rules to a single job.

    Generic keywords never count towards the skill threshold. A job needs at
    least one specific (non-generic) skill, plus either a level signal or at
    least two specific skill matches.
    """
    title = _normalise_for_matching(job.title)
    if _matching_terms(title, EXCLUDE_TITLE_TERMS):
        return None

    location = _normalise_for_matching(job.location)
    if _matching_terms(location, BLOCKED_LOCATIONS):
        return None

    searchable = _normalise_for_matching(
        " ".join([job.title, *job.tags, *job.job_types, job.description])
    )

    categories: list[str] = []
    matched_skills: list[str] = []
    seen_skills: set[str] = set()
    for category, terms in SKILL_GROUPS.items():
        category_hits: list[str] = []
        for term in terms:
            if term in GENERIC_TERMS or term in seen_skills:
                continue
            if _has_term(searchable, term):
                seen_skills.add(term)
                category_hits.append(term)
                matched_skills.append(term)
        if category_hits:
            categories.append(category)

    generic_matches = tuple(
        term for term in _GENERIC_TERMS_SORTED if _has_term(searchable, term)
    )

    if not matched_skills:
        return None

    level_hits = _matching_terms(searchable, LEVEL_TERMS)
    level_match = level_hits[0] if level_hits else None
    if level_match is None and len(matched_skills) < 2:
        return None

    return MatchResult(
        job=job,
        categories=tuple(categories),
        matched_skills=tuple(matched_skills),
        level_match=level_match,
        generic_matches=generic_matches,
    )


# ---------------------------------------------------------------------------
# API fetching
# ---------------------------------------------------------------------------


def build_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
    )
    return session


def _get_json(
    session: requests.Session, url: str, source: str
) -> dict[str, Any] | None:
    """GET a JSON object, retrying transient failures up to three times."""
    total_attempts = API_MAX_RETRIES + 1
    for attempt in range(total_attempts):
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT)
            status = response.status_code
            if 200 <= status < 300:
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("API returned a non-object JSON payload")
                return payload
            if status in {408, 425, 429} or status >= 500:
                raise requests.HTTPError(f"HTTP {status}", response=response)
            print(
                f"[warn] {source} API returned HTTP {status}; skipping this source.",
                file=sys.stderr,
            )
            return None
        except (requests.RequestException, ValueError) as exc:
            if attempt >= API_MAX_RETRIES:
                print(
                    f"[warn] {source} API failed after {attempt + 1} attempts: "
                    f"{exc}; skipping this source.",
                    file=sys.stderr,
                )
                return None
            print(
                f"[warn] {source} API request failed "
                f"(attempt {attempt + 1}/{total_attempts}): {exc}; "
                f"retrying in {2 ** attempt}s.",
                file=sys.stderr,
            )
            time.sleep(2 ** attempt)
    return None


def parse_remotive_jobs(payload: dict[str, Any]) -> list[Job]:
    raw_jobs = payload.get("jobs")
    if not isinstance(raw_jobs, list):
        return []

    jobs: list[Job] = []
    for item in raw_jobs:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not _is_valid_http_url(url):
            continue

        title = strip_html(item.get("title")) or "Untitled role"
        company = strip_html(item.get("company_name")) or "Unknown company"
        location = strip_html(item.get("candidate_required_location")) or "Remote"
        description = strip_html(item.get("description"))
        job_type = strip_html(item.get("job_type"))
        tags = _as_text_list(item.get("tags"))
        job_types = (job_type,) if job_type else ()

        jobs.append(
            Job(
                id=_make_job_id("remotive", item.get("id"), url),
                title=title,
                company=company,
                url=url,
                location=location,
                source="Remotive",
                description=description,
                tags=tags,
                job_types=job_types,
            )
        )
    return jobs


def parse_arbeitnow_jobs(payload: dict[str, Any]) -> list[Job]:
    raw_jobs = payload.get("data")
    if not isinstance(raw_jobs, list):
        return []

    jobs: list[Job] = []
    for item in raw_jobs:
        if not isinstance(item, dict) or not item.get("remote"):
            continue
        url = str(item.get("url") or "").strip()
        if not _is_valid_http_url(url):
            continue

        title = strip_html(item.get("title")) or "Untitled role"
        company = strip_html(item.get("company_name")) or "Unknown company"
        location = strip_html(item.get("location")) or "Remote"
        description = strip_html(item.get("description"))
        tags = _as_text_list(item.get("tags"))
        job_types = _as_text_list(item.get("job_types"))

        jobs.append(
            Job(
                id=_make_job_id("arbeitnow", item.get("slug"), url),
                title=title,
                company=company,
                url=url,
                location=location,
                source="Arbeitnow",
                description=description,
                tags=tags,
                job_types=job_types,
            )
        )
    return jobs


def fetch_remotive_jobs(session: requests.Session) -> list[Job]:
    payload = _get_json(session, REMOTIVE_URL, "Remotive")
    if payload is None:
        return []
    return parse_remotive_jobs(payload)


def fetch_arbeitnow_jobs(session: requests.Session) -> list[Job]:
    payload = _get_json(session, ARBEITNOW_URL, "Arbeitnow")
    if payload is None:
        return []
    return parse_arbeitnow_jobs(payload)


def fetch_all_jobs(session: requests.Session) -> list[Job]:
    """Fetch both sources independently and de-duplicate by normalised ID."""
    combined = [*fetch_remotive_jobs(session), *fetch_arbeitnow_jobs(session)]
    jobs: list[Job] = []
    seen_ids: set[str] = set()
    for job in combined:
        if job.id in seen_ids:
            continue
        seen_ids.add(job.id)
        jobs.append(job)
    return jobs


# ---------------------------------------------------------------------------
# Discord delivery
# ---------------------------------------------------------------------------


def build_embed(match: MatchResult) -> dict[str, Any]:
    """Build one Discord embed within the API's title/description limits."""
    job = match.job
    tags = " ".join(f"[{category}]" for category in match.categories)
    skills = ", ".join(match.matched_skills[:6])
    header_lines = [f"**Tags:** {tags}"]
    if skills:
        header_lines.append(f"**Matched skills:** {skills}")
    source_line = f"**Source:** {job.source}"
    location = _WHITESPACE_RE.sub(" ", job.location).strip() or "Remote"

    # Keep tags, skills, and source visible even if an API returns an
    # unusually long location; only the location needs truncating in practice.
    location_value = f"**Location:** {location}"
    fixed_length = len("\n".join([*header_lines, "**Location:** ", source_line]))
    available_for_location = EMBED_DESCRIPTION_LIMIT - fixed_length
    if len(location) > available_for_location:
        keep = max(0, available_for_location - 3)
        location_value = f"**Location:** {location[:keep].rstrip()}..."

    description = "\n".join([*header_lines, location_value, source_line])
    if len(description) > EMBED_DESCRIPTION_LIMIT:
        description = description[: EMBED_DESCRIPTION_LIMIT - 3].rstrip() + "..."

    return {
        "title": f"{job.title} — {job.company}"[:EMBED_TITLE_LIMIT],
        "url": job.url,
        "color": EMBED_COLOR,
        "description": description,
    }


def _embed_char_count(embed: dict[str, Any]) -> int:
    return len(str(embed.get("title", ""))) + len(str(embed.get("description", "")))


def chunk_embeds(
    embeds: Sequence[dict[str, Any]],
    size: int = MAX_EMBEDS_PER_MESSAGE,
) -> list[list[dict[str, Any]]]:
    """Split embeds into batches of at most ``size`` (default 10) embeds.

    Batches also stay within Discord's 6,000-character combined embed limit;
    a single generated embed is always far below that limit.
    """
    if size < 1:
        raise ValueError("size must be at least 1")

    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_chars = 0

    for embed in embeds:
        embed_chars = _embed_char_count(embed)
        exceeds_size = len(current) >= size
        exceeds_total = current_chars + embed_chars > DISCORD_EMBED_TOTAL_LIMIT
        if current and (exceeds_size or exceeds_total):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(embed)
        current_chars += embed_chars

    if current:
        chunks.append(current)
    return chunks


def _retry_after_seconds(response: requests.Response) -> float:
    """Read Discord's retry_after value, with header/default fallbacks."""
    try:
        payload = response.json()
    except ValueError:
        payload = None

    if isinstance(payload, dict) and "retry_after" in payload:
        try:
            return max(0.0, float(payload["retry_after"]))
        except (TypeError, ValueError):
            pass

    header = response.headers.get("Retry-After") if response.headers else None
    if header is not None:
        try:
            return max(0.0, float(header))
        except (TypeError, ValueError):
            pass
    return 1.0


def _post_discord_chunk(
    session: requests.Session,
    webhook_url: str,
    payload: dict[str, Any],
) -> bool:
    """POST one webhook payload, respecting a 429 rate limit with one retry."""
    for attempt in range(2):
        try:
            response = session.post(
                webhook_url, json=payload, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException as exc:
            print(f"[error] Discord webhook request failed: {exc}", file=sys.stderr)
            return False

        if response.status_code == 429 and attempt == 0:
            delay = _retry_after_seconds(response)
            print(
                f"[warn] Discord rate limit hit; retrying in {delay:.2f}s.",
                file=sys.stderr,
            )
            time.sleep(delay)
            continue

        if 200 <= response.status_code < 300:
            return True

        body = _WHITESPACE_RE.sub(" ", response.text or "")[:300]
        print(
            f"[error] Discord webhook returned HTTP {response.status_code}: {body}",
            file=sys.stderr,
        )
        return False

    return False


def send_discord_digest(
    webhook_url: str,
    matches: Sequence[MatchResult],
    session: requests.Session | None = None,
) -> DigestResult:
    """Send matching jobs as Discord embeds in chunks of at most 10.

    Returns the IDs that were successfully delivered. On a failed chunk the
    function stops and reports ``delivered_all=False`` so callers can leave
    unsent jobs out of the seen state and retry them on the next run.
    """
    if not webhook_url:
        raise ValueError("DISCORD_WEBHOOK_URL is not set")

    selected = list(matches[:MAX_ALERTS_PER_RUN])
    if not selected:
        return DigestResult(sent_job_ids=(), delivered_all=True)

    owns_session = session is None
    active_session = session if session is not None else build_session()
    sent_job_ids: list[str] = []
    delivered_all = True

    try:
        embeds = [build_embed(match) for match in selected]
        embed_chunks = chunk_embeds(embeds)
        match_chunks: list[list[MatchResult]] = []
        offset = 0
        for embed_chunk in embed_chunks:
            match_chunks.append(selected[offset : offset + len(embed_chunk)])
            offset += len(embed_chunk)

        for chunk_index, (match_chunk, embed_chunk) in enumerate(
            zip(match_chunks, embed_chunks)
        ):
            payload: dict[str, Any] = {
                "embeds": embed_chunk,
                "allowed_mentions": {"parse": []},
            }
            if chunk_index == 0:
                payload["content"] = (
                    f"Found **{len(selected)}** new matching remote job(s):"
                )

            if not _post_discord_chunk(active_session, webhook_url, payload):
                delivered_all = False
                break
            sent_job_ids.extend(match.job.id for match in match_chunk)
    finally:
        if owns_session:
            active_session.close()

    return DigestResult(sent_job_ids=tuple(sent_job_ids), delivered_all=delivered_all)


# ---------------------------------------------------------------------------
# Seen-state management
# ---------------------------------------------------------------------------


def _dedupe_preserve_order(values: Iterable[str]) -> list[str]:
    """De-duplicate while preserving the order of first appearance."""
    return list(dict.fromkeys(values))


def _normalise_seen(values: Iterable[str]) -> list[str]:
    cleaned = [value for value in values if isinstance(value, str) and value]
    return _dedupe_preserve_order(cleaned)[-MAX_SEEN:]


def load_seen(path: Path = SEEN_FILE) -> list[str]:
    if not path.exists():
        return []
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError) as exc:
        print(
            f"[warn] Could not read {path}: {exc}; starting with an empty seen list.",
            file=sys.stderr,
        )
        return []

    if not isinstance(raw, list):
        print(
            f"[warn] {path} does not contain a JSON list; starting with an empty seen list.",
            file=sys.stderr,
        )
        return []

    string_ids: list[str] = []
    for value in raw:
        if isinstance(value, str):
            string_ids.append(value)
        elif isinstance(value, int) and not isinstance(value, bool):
            string_ids.append(str(value))
    return _normalise_seen(string_ids)


def merge_seen(existing: Sequence[str], additions: Iterable[str]) -> list[str]:
    """Append new IDs, de-duplicate, and retain the newest MAX_SEEN entries."""
    return _normalise_seen([*existing, *additions])


def save_seen(ids: Sequence[str], path: Path = SEEN_FILE) -> None:
    """Atomically write the seen list as pretty-printed JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.tmp")
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(list(ids), handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_dry_run(
    matches: Sequence[MatchResult],
    fetched_count: int,
    unseen_count: int,
) -> None:
    selected = list(matches[:MAX_ALERTS_PER_RUN])
    overflow = list(matches[MAX_ALERTS_PER_RUN:])
    print(
        f"[dry-run] Fetched {fetched_count} job(s); {unseen_count} unseen; "
        f"{len(matches)} matching; {len(selected)} would be sent now; "
        f"{len(overflow)} deferred."
    )

    if not matches:
        print("[dry-run] No new matching jobs found.")
        return

    def print_match(index: int, match: MatchResult) -> None:
        tags = " ".join(f"[{category}]" for category in match.categories)
        job = match.job
        skills = ", ".join(match.matched_skills[:6])
        print(f"{index}. {tags} {job.title} — {job.company}")
        print(f"   Source: {job.source} | Location: {job.location}")
        print(f"   Matched skills: {skills}")
        print(f"   URL: {job.url}")

    number = 1
    print("\nWould send in this run:")
    if selected:
        for match in selected:
            print_match(number, match)
            number += 1
    else:
        print("  (none)")

    if overflow:
        print("\nDeferred to a later run (left unseen because of the per-run cap):")
        for match in overflow:
            print_match(number, match)
            number += 1


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch remote jobs, match entry-level / junior technical roles, "
            "and post a digest to a Discord webhook."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print matching jobs without posting to Discord or modifying "
            "seen_jobs.json."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    dry_run: bool = bool(args.dry_run)
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    if not dry_run and not webhook_url:
        print(
            "[error] DISCORD_WEBHOOK_URL is not set. Add it as a GitHub Actions "
            "secret or environment variable, or run with --dry-run.",
            file=sys.stderr,
        )
        return 1

    seen = load_seen()
    seen_set = set(seen)

    with build_session() as session:
        jobs = fetch_all_jobs(session)
        unseen_jobs = [job for job in jobs if job.id not in seen_set]

        matches: list[MatchResult] = []
        nonmatching_ids: list[str] = []
        for job in unseen_jobs:
            result = match_job(job)
            if result is None:
                nonmatching_ids.append(job.id)
            else:
                matches.append(result)

        selected = matches[:MAX_ALERTS_PER_RUN]
        overflow_count = max(0, len(matches) - len(selected))

        if dry_run:
            _print_dry_run(matches, len(jobs), len(unseen_jobs))
            return 0

        digest = send_discord_digest(webhook_url, selected, session=session)

    # Overflow matches are deliberately NOT added: they must be retried on a
    # later run. Only non-matches and successfully delivered matches are saved.
    updated_seen = merge_seen(seen, [*nonmatching_ids, *digest.sent_job_ids])
    if updated_seen != seen:
        save_seen(updated_seen)

    if not digest.delivered_all:
        unsent_count = (
            len(selected) - len(digest.sent_job_ids) + overflow_count
        )
        print(
            f"[error] Discord delivery failed after sending "
            f"{len(digest.sent_job_ids)} job(s). Saved delivered and non-matching "
            f"IDs; {unsent_count} matching job(s) remain unseen for the next run.",
            file=sys.stderr,
        )
        return 1

    print(
        f"[info] Fetched {len(jobs)} job(s); {len(unseen_jobs)} unseen; "
        f"{len(matches)} matched; sent {len(digest.sent_job_ids)} alert(s); "
        f"{overflow_count} deferred; seen list now has {len(updated_seen)} ID(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
