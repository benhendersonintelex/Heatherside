import datetime
import json
import os
import re
import requests
from bs4 import BeautifulSoup

INFANT_URL = "https://www.heathersideinfantschool.co.uk/calendar/?calid=1&pid=6&viewid=1"
JUNIOR_URL = "https://www.heatherside-jun.hants.sch.uk/page/?title=Newsletters+and+Whole+School+Events&pid=30"
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en-US;q=0.9,en;q=0.8",
    "Referer": "https://www.google.co.uk/",
}


def try_direct_fetch(url: str) -> tuple[str, BeautifulSoup | None]:
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=20)
        if resp.status_code == 403:
            print(f"Info: {url} returned 403 from GitHub runner IP — using Gemini web grounding.")
            return "", None
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "footer"]):
            tag.decompose()
        text = re.sub(r"\n{2,}", "\n", soup.get_text("\n", strip=True))
        return text[:15000], soup
    except Exception as exc:
        print(f"Info: direct fetch skipped for {url} ({exc})")
        return "", None


def find_latest_sway_url(soup: BeautifulSoup | None) -> str:
    if not soup:
        return JUNIOR_URL
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "sway.cloud.microsoft" in href or "sway.office.com" in href:
            return href
    return JUNIOR_URL


def load_existing_future_events(today_iso: str) -> list[dict]:
    if not os.path.exists("events.json"):
        return []
    try:
        with open("events.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("events", []) if isinstance(data, dict) else data
        return [e for e in items if isinstance(e, dict) and e.get("date", "") >= today_iso]
    except Exception:
        return []


def extract_events_with_gemini(
    infant_text: str,
    junior_text: str,
    latest_sway_url: str,
    today: datetime.date,
) -> list[dict]:
    if not GEMINI_API_KEY:
        print("Warning: GEMINI_API_KEY secret is not set.")
        return []

    scraped_context = ""
    if infant_text.strip() or junior_text.strip():
        scraped_context = f"""
Directly scraped page text (combine with Google Search results):
--- INFANT CALENDAR ---
{infant_text[:6000]}

--- JUNIOR NEWSLETTERS / SWAY ({latest_sway_url}) ---
{junior_text[:8000]}
"""

    prompt = f"""Today's date is {today.isoformat()}.
Use Google Search to check the latest official dates, term dates, calendar entries, and weekly Sway newsletters for:
1. Heatherside Infant School, Fleet, Hampshire (heathersideinfantschool.co.uk) — especially Year 1 and Whole School events.
2. Heatherside Junior School, Fleet, Hampshire (heatherside-jun.hants.sch.uk) — especially Year 3 and Whole School events, including weekly Sway newsletter reminders.

Extract real, specific upcoming school events on or after {today.isoformat()}.
{scraped_context}

Respond with ONLY a valid JSON array (no markdown fences, no commentary) where each object has:
- "school": "Infant" or "Junior"
- "yearGroup": "Year R", "Year 1", "Year 2", "Year 3", "Year 4", "Year 5", "Year 6", or "Whole School"
- "date": "YYYY-MM-DD"
- "title": concise event title (NEVER generic link text like "Newsletter 5th March Sway Link" or "Go to this Sway")
- "actionType": "Arbor / Scopay", "Bring / Wear", "Parent Attend", or "Info Only"
- "actionText": short action reminder (or "" if Info Only)
- "notes": 1-2 sentence parent summary with times/details
"""

    api_url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3-flash-preview:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    resp = requests.post(api_url, json=payload, timeout=60)
    if not resp.ok:
        print(f"Gemini API error ({resp.status_code}): {resp.text[:400]}")
        resp.raise_for_status()

    data = resp.json()
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "\n".join(p.get("text", "") for p in parts if "text" in p).strip()
    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.I).strip()

    match = re.search(r"\[.*\]", raw_text, flags=re.S)
    if not match:
        print("Info: Gemini returned no JSON array. Raw output:", raw_text[:300])
        return []

    items = json.loads(match.group(0))
    cleaned = []
    for item in items:
        date_str = str(item.get("date", "")).strip()
        title_str = str(item.get("title", "")).strip()
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str) or date_str < today.isoformat():
            continue
        if not title_str or re.search(r"sway\s*link|go\s+to\s+this\s+sway|read\s+full\s+story", title_str, re.I):
            continue

        school = "Infant" if str(item.get("school", "")).lower().startswith("inf") else "Junior"
        cleaned.append({
            "school": school,
            "yearGroup": item.get("yearGroup") or "Whole School",
            "date": date_str,
            "title": title_str,
            "actionType": item.get("actionType") or "Info Only",
            "actionText": item.get("actionText") or "",
            "notes": item.get("notes") or "",
            "sourceType": "newsletter",
            "newsletterLabel": "Infant School Calendar" if school == "Infant" else "Junior Newsletter / Sway",
            "newsletterUrl": INFANT_URL if school == "Infant" else latest_sway_url,
        })
    return cleaned


def main():
    today = datetime.date.today()
    today_iso = today.isoformat()

    infant_text, _ = try_direct_fetch(INFANT_URL)
    junior_hub_text, junior_soup = try_direct_fetch(JUNIOR_URL)
    latest_sway_url = find_latest_sway_url(junior_soup)
    sway_text, _ = try_direct_fetch(latest_sway_url) if latest_sway_url != JUNIOR_URL else ("", None)
    combined_junior = f"{junior_hub_text}\n{sway_text}".strip()

    fresh_events = extract_events_with_gemini(infant_text, combined_junior, latest_sway_url, today)
    existing_events = load_existing_future_events(today_iso)

    merged_by_key = {}
    for ev in existing_events + fresh_events:
        key = f"{ev['school']}|{ev['date']}|{ev['title'].lower().strip()}"
        merged_by_key[key] = ev

    final_events = sorted(merged_by_key.values(), key=lambda e: (e["date"], e["school"]))

    payload = {
        "updatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "events": final_events,
    }
    with open("events.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    print(f"Saved {len(final_events)} upcoming events ({len(fresh_events)} newly extracted by Gemini).")


if __name__ == "__main__":
    main()
