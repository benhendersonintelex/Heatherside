import datetime
import json
import os
import re
import time
import requests

# ==============================================================================
# CONFIGURATION
# ==============================================================================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

INFANT_CALENDAR_URL = "https://www.heathersideinfantschool.co.uk/calendar/?calid=1&pid=6&viewid=1"
JUNIOR_HUB_URL = "https://www.heatherside-jun.hants.sch.uk/page/?title=Newsletters+and+Whole+School+Events&pid=30"

MODELS_TO_TRY = [
    "gemini-3-flash-preview",
    "gemini-3.1-flash-lite-preview",
]

NOISE_PATTERNS = [
    re.compile(r"^newsletter\b.*(sway\s*link|pdf)?$", re.I),
    re.compile(r"^heatherside\s+(junior|infant)\s+school\s+newsletter\b", re.I),
    re.compile(r"^go\s+to\s+this\s+sway$", re.I),
    re.compile(r"^read\s+full\s+story$", re.I),
]


def is_noise_title(title: str) -> bool:
    t = (title or "").strip()
    return not t or any(p.match(t) for p in NOISE_PATTERNS)


def fetch_updates_via_gemini(today_iso: str) -> list[dict]:
    """
    Uses Gemini with Google Search grounding exclusively to check both
    Heatherside Infant School and Heatherside Junior School calendars/newsletters
    and extract structured upcoming events.
    """
    if not GEMINI_API_KEY:
        print("Error: GEMINI_API_KEY secret is not set.")
        return []

    prompt = (
        f"Search the web for the latest upcoming school calendar dates, diary dates, and weekly Sway newsletters for:\n"
        f"1. Heatherside Infant School (Fleet, Hampshire — specifically Year 1 and Whole School)\n"
        f"2. Heatherside Junior School (Fleet, Hampshire — specifically Year 3 and Whole School)\n"
        f"Only include upcoming events on or after {today_iso}.\n"
        "Ignore generic newsletter link titles like 'Newsletter 5th March Sway Link' or 'Go to this Sway'. "
        "Extract real school events, trips, non-uniform days, performances, parent evenings, deadlines, and term dates.\n"
        "Return ONLY a valid JSON array (no markdown fences) where each object has keys:\n"
        '- "school": "Infant" or "Junior"\n'
        '- "yearGroup": "Year 1", "Year 3", or "Whole School"\n'
        '- "date": "YYYY-MM-DD"\n'
        '- "title": concise event title\n'
        '- "actionType": "Arbor / Scopay", "Bring / Wear", "Parent Attend", or "Info Only"\n'
        '- "actionText": short parent action summary (or empty string)\n'
        '- "notes": helpful details\n'
        '- "newsletterUrl": source URL if known'
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    resp = None
    for model_name in MODELS_TO_TRY:
        api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        try:
            print(f"Querying {model_name} with Google Search grounding...")
            resp = requests.post(api_url, json=payload, timeout=60)
            if resp.ok:
                print(f"Success: Extracted events via {model_name}.")
                break
            err_msg = ""
            try:
                err_msg = resp.json().get("error", {}).get("message", "")
            except Exception:
                err_msg = resp.text[:200]
            print(f"Warning: {model_name} returned HTTP {resp.status_code}: {err_msg.splitlines()[0] if err_msg else ''}")
            if resp.status_code in (404, 429):
                time.sleep(2.0)
                continue
        except Exception as req_err:
            print(f"Warning: Request error on {model_name}: {req_err}")

    if not resp or not resp.ok:
        print("Warning: Gemini could not complete search this run; keeping existing events.json.")
        return []

    data = resp.json()
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "\n".join(p.get("text", "") for p in parts).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.I).strip()

    start_idx = cleaned.find("[")
    end_idx = cleaned.rfind("]")
    if start_idx == -1 or end_idx == -1:
        print("Warning: Gemini response did not contain a JSON array.")
        return []

    try:
        items = json.loads(cleaned[start_idx : end_idx + 1])
    except json.JSONDecodeError as parse_err:
        print(f"Warning: Failed to parse Gemini JSON ({parse_err})")
        return []

    valid_events = []
    for idx, item in enumerate(items):
        school = "Infant" if str(item.get("school", "")).strip().lower() == "infant" else "Junior"
        date_str = str(item.get("date", "")).strip()
        title = str(item.get("title", "")).strip()
        if not re.match(r"^202\d-\d{2}-\d{2}$", date_str) or date_str < today_iso or is_noise_title(title):
            continue

        default_url = INFANT_CALENDAR_URL if school == "Infant" else JUNIOR_HUB_URL
        valid_events.append({
            "id": f"ev-gemini-{date_str}-{idx}",
            "school": school,
            "yearGroup": str(item.get("yearGroup") or "Whole School").strip(),
            "date": date_str,
            "title": title,
            "actionType": item.get("actionType") if item.get("actionType") in {
                "Arbor / Scopay", "Bring / Wear", "Parent Attend", "Info Only"
            } else "Info Only",
            "actionText": str(item.get("actionText") or "").strip(),
            "notes": str(item.get("notes") or "").strip(),
            "sourceType": "newsletter",
            "newsletterLabel": "Infant Calendar" if school == "Infant" else "Junior Newsletter / Sway",
            "newsletterUrl": str(item.get("newsletterUrl") or default_url).strip(),
        })

    return valid_events


def load_existing_events(path: str, today_iso: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        items = payload if isinstance(payload, list) else payload.get("events", [])
        return [
            e for e in items
            if e.get("date", "") >= today_iso and not is_noise_title(e.get("title", ""))
        ]
    except Exception:
        return []


def main() -> None:
    today_iso = datetime.date.today().isoformat()
    print(f"Running Gemini-only Heatherside school sync for {today_iso}...")

    new_events = fetch_updates_via_gemini(today_iso)
    existing_events = load_existing_events("events.json", today_iso)

    merged_by_sig: dict[str, dict] = {}
    for ev in existing_events + new_events:
        sig = f"{ev['school']}|{ev['date']}|{ev['title'].lower().strip()}"
        merged_by_sig[sig] = ev

    final_events = sorted(merged_by_sig.values(), key=lambda x: (x["date"], x["school"], x["title"]))

    with open("events.json", "w", encoding="utf-8") as f:
        json.dump(
            {
                "updatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "events": final_events,
            },
            f,
            indent=2,
            ensure_ascii=False,
        )

    print(f"Saved {len(final_events)} upcoming events to events.json ({len(new_events)} found via Gemini).")


if __name__ == "__main__":
    main()
