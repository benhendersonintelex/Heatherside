import datetime
import json
import os
import re
import time
import requests
from bs4 import BeautifulSoup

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

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}

NOISE_PATTERNS = [
    re.compile(r"^newsletter\b.*(sway\s*link|pdf)?$", re.I),
    re.compile(r"^heatherside\s+(junior|infant)\s+school\s+newsletter\b", re.I),
    re.compile(r"^go\s+to\s+this\s+sway$", re.I),
    re.compile(r"^read\s+full\s+story$", re.I),
]


def is_noise_title(title: str) -> bool:
    t = (title or "").strip()
    return not t or any(p.match(t) for p in NOISE_PATTERNS)


def fetch_page_text(url: str, label: str) -> tuple[str, str]:
    """
    Attempts to fetch a school page and, if it is the Junior Newsletters hub,
    follows the latest Microsoft Sway link. Gracefully handles 403 firewall blocks.
    """
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        if resp.status_code == 403 or "403 Forbidden" in resp.text[:800]:
            print(f"Info: {label} returned 403 Forbidden (e4education firewall) — will use Gemini Search grounding.")
            return "", url
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        text = soup.get_text("\n", strip=True)
        effective_url = url

        # If this is the Junior hub, look for the newest Microsoft Sway link and read it too
        if "heatherside-jun" in url:
            sway_link = soup.find("a", href=re.compile(r"sway\.(cloud\.microsoft|office\.com)", re.I))
            if sway_link and sway_link.get("href"):
                sway_url = sway_link["href"]
                try:
                    sway_resp = requests.get(sway_url, headers=HEADERS, timeout=20)
                    if sway_resp.ok:
                        sway_soup = BeautifulSoup(sway_resp.text, "html.parser")
                        text += "\n\n--- LATEST JUNIOR SWAY ---\n" + sway_soup.get_text("\n", strip=True)
                        effective_url = sway_url
                        print(f"Fetched latest Junior Sway: {sway_url}")
                except Exception as sway_err:
                    print(f"Warning: Could not fetch Sway link ({sway_err})")

        return text, effective_url
    except Exception as exc:
        print(f"Info: Could not directly fetch {label} ({exc}) — will use Gemini Search grounding.")
        return "", url


def call_gemini_extract(today_iso: str, scraped_context: str, use_search_grounding: bool) -> list[dict]:
    """
    Calls Gemini 3 Flash (with fallback to Gemini 3.1 Flash-Lite on 429/404)
    to extract structured upcoming school events as JSON.
    """
    if not GEMINI_API_KEY:
        print("Warning: GEMINI_API_KEY is not set. Skipping AI extraction.")
        return []

    if use_search_grounding:
        prompt = (
            f"Search the web for the latest upcoming school calendar dates and weekly newsletters for "
            f"Heatherside Infant School (Fleet, Hampshire - Year 1 and Whole School) and "
            f"Heatherside Junior School (Fleet, Hampshire - Year 3 and Whole School) on or after {today_iso}.\n"
            "Ignore generic newsletter link titles like 'Newsletter 5th March Sway Link' or 'Go to this Sway'. "
            "Only include real school events, trips, non-uniform days, performances, deadlines, and term dates.\n"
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
    else:
        prompt = (
            f"Extract all upcoming actionable school calendar events for parents on or after {today_iso} "
            "from the scraped Heatherside Infant School and Heatherside Junior School content below.\n"
            "Ignore generic link titles like 'Newsletter 5th March Sway Link' or 'Go to this Sway'.\n"
            "Return ONLY a valid JSON array (no markdown fences) where each object has keys:\n"
            '- "school": "Infant" or "Junior"\n'
            '- "yearGroup": "Year 1", "Year 3", or "Whole School"\n'
            '- "date": "YYYY-MM-DD"\n'
            '- "title": concise event title\n'
            '- "actionType": "Arbor / Scopay", "Bring / Wear", "Parent Attend", or "Info Only"\n'
            '- "actionText": short parent action summary (or empty string)\n'
            '- "notes": helpful details\n'
            '- "newsletterUrl": source URL\n\n'
            f"SCRAPED CONTENT:\n{scraped_context[:24000]}"
        )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.1},
    }
    if use_search_grounding:
        payload["tools"] = [{"google_search": {}}]

    resp = None
    for model_name in MODELS_TO_TRY:
        api_url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
        try:
            resp = requests.post(api_url, json=payload, timeout=60)
            if resp.ok:
                print(f"Success: Extracted events via {model_name} (search={use_search_grounding}).")
                break
            if resp.status_code in (404, 429):
                err_msg = ""
                try:
                    err_msg = resp.json().get("error", {}).get("message", "")
                except Exception:
                    err_msg = resp.text[:200]
                print(f"Info: {model_name} returned HTTP {resp.status_code} ({err_msg.splitlines()[0] if err_msg else ''}), trying next model...")
                time.sleep(2.0)
                continue
            print(f"Warning: {model_name} returned HTTP {resp.status_code}: {resp.text[:300]}")
        except Exception as req_err:
            print(f"Warning: Request error on {model_name}: {req_err}")

    if not resp or not resp.ok:
        if use_search_grounding:
            print("Info: Google Search grounding quota hit 429 — retrying standard Gemini extraction without search grounding...")
            return call_gemini_extract(today_iso, scraped_context, use_search_grounding=False)
        print("Warning: All Gemini model attempts hit quota limits; preserving existing events.json.")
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
            "id": f"ev-auto-{date_str}-{idx}",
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
    print(f"Running Heatherside school sync for {today_iso}...")

    infant_text, infant_url = fetch_page_text(INFANT_CALENDAR_URL, "Heatherside Infant Calendar")
    junior_text, junior_url = fetch_page_text(JUNIOR_HUB_URL, "Heatherside Junior Newsletters Hub")

    combined_context = ""
    if infant_text:
        combined_context += f"=== HEATHERSIDE INFANT SCHOOL ({infant_url}) ===\n{infant_text}\n\n"
    if junior_text:
        combined_context += f"=== HEATHERSIDE JUNIOR SCHOOL ({junior_url}) ===\n{junior_text}\n\n"

    # If direct scraping succeeded, parse that HTML text; if blocked by 403, use Google Search grounding
    if combined_context.strip():
        new_events = call_gemini_extract(today_iso, combined_context, use_search_grounding=False)
    else:
        new_events = call_gemini_extract(today_iso, "", use_search_grounding=True)

    # Merge with existing future events in events.json so nothing is lost if a run hits a quota limit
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

    print(f"Saved {len(final_events)} upcoming events to events.json ({len(new_events)} extracted this run).")


if __name__ == "__main__":
    main()
