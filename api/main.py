"""Reader app (stage 6): one FastAPI page with today's briefing, plus the same data as JSON.

Run: uvicorn api.main:app --reload

Which briefing: every clustering run's stories are kept. The page shows the LATEST run by default
(normally today's); `?date=2026-11-30` shows the last run of that day (this computer's time zone).
The header shows the run's own date, never just "today", so an old briefing can't pass for new.

What a story needs to appear (see docs/design_decisions.md):
- at least 2 sides (left/center/right) covered it, and
- its SHORT "what happened" passed the citation check AND the judge (summaries.valid = 1).
Ranking (pipeline/rank.py, shared with the pipeline): all three sides first, then distinct outlets,
then recency. Never which side covered it.

Layers: the card shows the SHORT texts; "Read more" opens the FULL texts in place.
Flagged (valid = 0) rows are never shown. Every side that covered a story keeps its column even
when its framing is flagged or missing. Article bodies are never shown.
"""
import math
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from pipeline import config, db, rank
from pipeline.citations import CITATION, cited_ids, split_sentences
from pipeline.ratings import BUCKETS, load_ratings
from pipeline.tag import story_key

MAX_STORIES = config.BRIEFING_STORIES   # a finite briefing with a clear end
LENGTHS = ("short", "full")
SIDE_LABELS = {"left": "Left-leaning", "center": "Center", "right": "Right-leaning"}
# "Who reported what" dots: show only which sides' articles a sentence cites (sourcing),
# never agreement or truth. Same side mapping as the lean chips (outlet_ratings.csv).
DOT_WORDS = {"left": "left-leaning", "center": "center", "right": "right-leaning"}
# Muted-column copy (reader-facing; see docs/design_decisions.md)
NOT_COVERED = "Not covered by {} outlets in our sources."
HELD_BACK = "Framing held back: it didn't pass our fact-check."
NOT_READY = "Framing not ready yet."
FULL_HELD_BACK = "The detailed version was held back: it didn't pass our fact-check."
FULL_NOT_READY = "The detailed version isn't ready yet."

READ_WPM = 200   # reading-time estimate for the hero strip: short texts only, 200 words a minute

app = FastAPI(title="Perspectives")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def load_stories(db_path, run_id: str | None = None) -> list[dict]:
    """One run's stories (default: the latest run) with their member articles
    (url, outlet, title, published_at; no body)."""
    run_id = run_id or db.latest_run_id(db_path=db_path)
    conn = db.connect(db_path)
    try:
        stories = [dict(r) for r in conn.execute("SELECT * FROM stories WHERE run_id = ?", (run_id,))]
        rows = conn.execute(
            "SELECT sa.story_id, a.id, a.outlet, a.url, a.title, a.published_at "
            "FROM story_articles sa JOIN articles a ON a.id = sa.article_id "
            "JOIN stories s ON s.id = sa.story_id WHERE s.run_id = ?", (run_id,)).fetchall()
    finally:
        conn.close()
    members: dict[str, list[dict]] = {}
    for r in rows:
        members.setdefault(r["story_id"], []).append(
            {"id": r["id"], "outlet": r["outlet"], "url": r["url"], "title": r["title"],
             "published_at": r["published_at"]})
    for s in stories:
        s["articles"] = members.get(s["id"], [])
    return stories


def load_texts(db_path):
    """Summaries {(story_key, length): row}, framings {(story_key, side, length): row} and
    topics {story_key: topic}. Each row is {"text", "valid"}; flagged rows are kept here only
    so the page can say "held back" instead of "not ready". Their text is never rendered."""
    conn = db.connect(db_path)
    try:
        summaries = {(r["story_key"], r["length"]): {"text": r["text"], "valid": r["valid"]}
                     for r in conn.execute("SELECT story_key, length, text, valid FROM summaries")}
        framings = {(r["story_key"], r["side"], r["length"]): {"text": r["text"], "valid": r["valid"]}
                    for r in conn.execute("SELECT story_key, side, length, text, valid FROM framings")}
        topics = {r["story_key"]: r["topic"] for r in conn.execute("SELECT story_key, topic FROM story_topics")}
    finally:
        conn.close()
    return summaries, framings, topics


def split_citations(text: str, numbers: dict[str, int]) -> list[dict]:
    """Split AI text into text parts and citation parts.
    Adjacent citations ("[a][b, c]", "[a] [b]") become ONE part {"cites": [1, 2, 5]} (sorted,
    no duplicates), shown as a single superscript. Unknown ids are dropped, so a raw id is
    never shown. Whitespace before a citation is removed so it sits right after the word/period."""
    parts: list[dict] = []
    pos = 0
    for m in CITATION.finditer(text):
        between = text[pos:m.start()]
        ids = [numbers[i.strip()] for i in m.group(1).split(",") if i.strip() in numbers]
        if parts and "cites" in parts[-1] and not between.strip():
            parts[-1]["cites"] = sorted(set(parts[-1]["cites"]) | set(ids))   # same cluster
        else:
            if between.rstrip():
                parts.append({"text": between.rstrip()})
            if ids:
                parts.append({"cites": sorted(set(ids))})
            elif between != between.rstrip():
                parts.append({"text": " "})
        pos = m.end()
    if pos < len(text):
        parts.append({"text": text[pos:]})
    # an all-unknown citation group that ended up empty leaves nothing behind
    return [p for p in parts if p.get("cites") or p.get("text")]


def layer(row: dict | None, numbers: dict[str, int]) -> dict:
    """One text at one length: {"status": "ok"|"held_back"|"missing", "parts": [...] or None}."""
    if row is None:
        return {"status": "missing", "parts": None}
    if not row["valid"]:
        return {"status": "held_back", "parts": None}
    return {"status": "ok", "parts": split_citations(row["text"], numbers)}


def sentence_sides(sentence: str, side_of: dict[str, str | None]) -> list[str]:
    """Sides whose articles this sentence cites: one entry per side, in left, center, right
    order. Unknown ids and unrated outlets contribute nothing."""
    cited = {side_of.get(i) for i in cited_ids(sentence)}
    return [side for side in BUCKETS if side in cited]


def summary_layer(row: dict | None, numbers: dict[str, int], side_of: dict[str, str | None]) -> dict:
    """Like layer(), plus "sentences": [{"parts", "sides"}] so each sentence can carry its dots.
    Sentences come from pipeline.citations.split_sentences (the same splitter the checks use)."""
    out = layer(row, numbers)
    if out["status"] == "ok":
        out["sentences"] = [{"parts": split_citations(sent, numbers), "sides": sentence_sides(sent, side_of)}
                            for sent in split_sentences(row["text"])]
    else:
        out["sentences"] = None
    return out


def briefing(db_path=None, ratings: dict[str, str] | None = None, run_id: str | None = None) -> list[dict]:
    """One run's stories (default: the latest run), ready to render (also served as JSON)."""
    db_path = db_path or config.DB_PATH
    ratings = load_ratings() if ratings is None else ratings
    summaries, framings, topics = load_texts(db_path)
    order = {side: i for i, side in enumerate(BUCKETS)}
    out = []
    for s in load_stories(db_path, run_id):
        arts = s["articles"]
        for a in arts:
            a["side"] = ratings.get(a["outlet"])   # None = outlet without a rating
        covered = [side for side in BUCKETS if any(a["side"] == side for a in arts)]
        key = story_key(a["id"] for a in arts)
        short = summaries.get((key, "short"))
        if len(covered) < 2 or not (short and short["valid"]):
            continue
        # Originals listed by side, then outlet; citation numbers follow this list.
        arts.sort(key=lambda a: (order.get(a["side"], len(BUCKETS)), a["outlet"], a["id"]))
        numbers = {a["id"]: n for n, a in enumerate(arts, 1)}
        articles = [{"number": numbers[a["id"]], "id": a["id"], "outlet": a["outlet"], "side": a["side"],
                     "title": a["title"], "url": a["url"], "published_at": a["published_at"]} for a in arts]
        side_of = {a["id"]: a["side"] for a in arts}
        sides = []
        for side in BUCKETS:   # all three columns, always in the same order
            side_arts = [a for a in articles if a["side"] == side]
            col = {"side": side, "label": SIDE_LABELS[side], "covered": bool(side_arts),
                   "outlets": sorted({a["outlet"] for a in side_arts}), "articles": side_arts}
            if side_arts:
                col["framing"] = {n: layer(framings.get((key, side, n)), numbers) for n in LENGTHS}
            else:
                col["framing"] = None
                col["note"] = NOT_COVERED.format(SIDE_LABELS[side].lower())
            sides.append(col)
        out.append({
            "key": key,
            "topic": topics.get(key),
            "headline": s["headline"],
            "n_outlets": len({a["outlet"] for a in arts}),
            "outlets_by_side": {c["side"]: len(c["outlets"]) for c in sides},
            "last_published": max(a["published_at"] for a in arts),
            "summary": {n: summary_layer(summaries.get((key, n)), numbers, side_of) for n in LENGTHS},
            "sides": sides,
            "articles": articles,
        })
    # All three sides first, then breadth of coverage, then recency. Lean is never part of it.
    out.sort(key=lambda s: rank.rank_key(s["articles"], ratings), reverse=True)
    return out[:MAX_STORIES]


def render_parts(parts: list[dict], articles: list[dict]) -> Markup:
    """Text with each citation cluster as ONE small superscript: <sup>1, 2, 5</sup>, where each
    number links to that original article (same number as in the originals list)."""
    by_number = {a["number"]: a for a in articles}
    html = []
    for p in parts:
        if "text" in p:
            html.append(escape(p["text"]))
            continue
        links = [Markup('<a href="{}" target="_blank" rel="noopener" title="{}">{}</a>').format(
                     by_number[n]["url"], f'{by_number[n]["outlet"]}: {by_number[n]["title"]}', n)
                 for n in p["cites"]]
        html.append(Markup('<sup class="cites">{}</sup>').format(Markup(", ").join(links)))
    return Markup("").join(html)


def render_dots(sides: list[str]) -> Markup:
    """Small colored dots for the sides a sentence cites, with a tooltip and visually hidden
    text, so the meaning never depends on color alone."""
    if not sides:
        return Markup("")
    label = "Cited from " + ", ".join(DOT_WORDS[s] for s in sides) + " outlets"
    dots = Markup("").join(Markup('<span class="dot {}" aria-hidden="true"></span>').format(s) for s in sides)
    return Markup('<span class="dots" title="{}">{}<span class="visually-hidden">{}</span></span>').format(
        label, dots, f" ({label.lower()})")


def render_sentences(sentences: list[dict], articles: list[dict]) -> Markup:
    """Each sentence with its superscript citations, then its side dots."""
    return Markup(" ").join(render_parts(s["parts"], articles) + render_dots(s["sides"]) for s in sentences)


def page_stats(stories: list[dict]) -> dict:
    """Numbers for the hero strip and the end card, computed only from what the page shows:
    distinct articles and outlets across the briefing, articles per side, and an estimated reading
    time for the default (short) view."""
    articles = {a["id"]: a for s in stories for a in s["articles"]}
    by_side = {side: sum(1 for a in articles.values() if a["side"] == side) for side in BUCKETS}
    words = 0
    for s in stories:
        texts = [s["summary"]["short"]] + [c["framing"]["short"] for c in s["sides"] if c["covered"]]
        for t in texts:
            if t["status"] == "ok":
                words += sum(len(p["text"].split()) for p in t["parts"] if "text" in p)
    return {"n_stories": len(stories), "n_articles": len(articles),
            "n_outlets": len({a["outlet"] for a in articles.values()}), "by_side": by_side,
            "minutes": max(1, math.ceil(words / READ_WPM)) if stories else 0}


templates.env.globals["render_parts"] = render_parts
templates.env.globals["render_sentences"] = render_sentences


def pick_run(day: str | None) -> tuple[str | None, date | None]:
    """(run_id, its local date) for ?date=YYYY-MM-DD, or the latest run when no date is given.
    400 for a malformed date; 404 if no briefing was saved for that day."""
    on_date = None
    if day:
        try:
            on_date = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, "date must look like 2026-11-30")
    run_id = db.latest_run_id(on_date, config.DB_PATH)
    if run_id is None:
        if on_date:
            raise HTTPException(404, f"No briefing was saved for {on_date.isoformat()}.")
        return None, None
    return run_id, db.run_time(run_id).astimezone().date()


@app.get("/", response_class=HTMLResponse)
def index(request: Request, expand: str | None = None, date: str | None = None):
    """?date=2026-11-30 shows that day's briefing (default: the latest).
    ?expand=first or ?expand=<story_key> renders that card's details open (for screenshots)."""
    run_id, day = pick_run(date)
    stories = briefing(run_id=run_id) if run_id else []
    open_key = stories[0]["key"] if expand == "first" and stories else expand
    is_today = day is None or day == datetime.now().date()
    return templates.TemplateResponse(request, "briefing.html", {
        "stories": stories, "open_key": open_key, "stats": page_stats(stories),
        "side_words": DOT_WORDS,
        "today": (day or datetime.now().date()).strftime("%A, %B %-d, %Y"),
        "briefing_label": "Today's briefing" if is_today else "Briefing",
        "day_word": "Today" if is_today else "This briefing",
        "notes": {"held_back": HELD_BACK, "missing": NOT_READY},
        "full_notes": {"held_back": FULL_HELD_BACK, "missing": FULL_NOT_READY}})


@app.get("/api/briefing")
def api_briefing(date: str | None = None):
    run_id, day = pick_run(date)
    return {"date": day.isoformat() if day else None, "run_id": run_id,
            "stories": briefing(run_id=run_id) if run_id else []}
