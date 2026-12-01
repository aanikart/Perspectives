"""Reader app (stage 5): one FastAPI page with today's briefing, plus the same data as JSON.

Run: uvicorn api.main:app --reload

What a story needs to appear (see docs/design_decisions.md):
- at least 2 sides (left/center/right) covered it, and
- its neutral summary passed the citation check AND the judge (summaries.valid = 1).
Ranking uses only coverage breadth (distinct outlets) and recency, never outlet lean.
Flagged (valid = 0) summaries and framings are never shown. Article bodies are never shown.
"""
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from pipeline import config, db
from pipeline.citations import CITATION
from pipeline.ratings import BUCKETS, load_ratings
from pipeline.tag import story_key

MAX_STORIES = 10   # a finite briefing with a clear end
SIDE_LABELS = {"left": "Left", "center": "Center", "right": "Right"}

app = FastAPI(title="Perspectives")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def load_stories(db_path) -> list[dict]:
    """Current stories with their member articles (url, outlet, title, published_at; no body)."""
    conn = db.connect(db_path)
    try:
        stories = [dict(r) for r in conn.execute("SELECT * FROM stories")]
        rows = conn.execute(
            "SELECT sa.story_id, a.id, a.outlet, a.url, a.title, a.published_at "
            "FROM story_articles sa JOIN articles a ON a.id = sa.article_id").fetchall()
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


def valid_texts(db_path):
    """({story_key: summary text}, {(story_key, side): framing text}), valid rows only."""
    conn = db.connect(db_path)
    try:
        summaries = {r["story_key"]: r["text"] for r in
                     conn.execute("SELECT story_key, text FROM summaries WHERE valid = 1")}
        framings = {(r["story_key"], r["side"]): r["text"] for r in
                    conn.execute("SELECT story_key, side, text FROM framings WHERE valid = 1")}
    finally:
        conn.close()
    return summaries, framings


def split_citations(text: str, numbers: dict[str, int]) -> list[dict]:
    """Split AI text into plain-text parts and citation parts.
    [a][b, c] -> parts {"text": ...} and {"cite": n, "id": article_id}. Unknown ids are dropped,
    so a raw id is never shown to the reader."""
    parts, pos = [], 0
    for m in CITATION.finditer(text):
        if m.start() > pos:
            parts.append({"text": text[pos:m.start()]})
        for aid in (i.strip() for i in m.group(1).split(",")):
            if aid in numbers:
                parts.append({"cite": numbers[aid], "id": aid})
        pos = m.end()
    if pos < len(text):
        parts.append({"text": text[pos:]})
    return parts


def briefing(db_path=None, ratings: dict[str, str] | None = None) -> list[dict]:
    """Today's stories, ready to render (also served as JSON)."""
    db_path = db_path or config.DB_PATH
    ratings = load_ratings() if ratings is None else ratings
    summaries, framings = valid_texts(db_path)
    out = []
    for s in load_stories(db_path):
        arts = s["articles"]
        for a in arts:
            a["side"] = ratings.get(a["outlet"])   # None = outlet without a rating
        sides = [side for side in BUCKETS if any(a["side"] == side for a in arts)]
        key = story_key(a["id"] for a in arts)
        if len(sides) < 2 or key not in summaries:
            continue
        # Originals listed by side, then outlet; citation numbers follow this list.
        order = {side: i for i, side in enumerate(BUCKETS)}
        arts.sort(key=lambda a: (order.get(a["side"], len(BUCKETS)), a["outlet"], a["id"]))
        numbers = {a["id"]: n for n, a in enumerate(arts, 1)}
        for a in arts:
            a["number"] = numbers[a["id"]]
        out.append({
            "key": key,
            "headline": s["headline"],
            "n_outlets": len({a["outlet"] for a in arts}),
            "last_published": max(a["published_at"] for a in arts),
            "sides": [{"side": side, "label": SIDE_LABELS[side],
                       "outlets": sorted({a["outlet"] for a in arts if a["side"] == side})}
                      for side in sides],
            "summary": split_citations(summaries[key], numbers),
            "framings": [{"side": side, "label": SIDE_LABELS[side],
                          "parts": (split_citations(framings[(key, side)], numbers)
                                    if (key, side) in framings else None)}
                         for side in sides],
            "articles": [{k: a[k] for k in ("number", "id", "outlet", "side", "title", "url")}
                         for a in arts],
        })
    # Breadth of coverage first, then recency. Lean is never part of the ranking.
    out.sort(key=lambda s: s["last_published"], reverse=True)
    out.sort(key=lambda s: s["n_outlets"], reverse=True)
    return out[:MAX_STORIES]


def render_parts(parts: list[dict], articles: list[dict]) -> Markup:
    """Text with each citation as a small numbered link to the original article."""
    urls = {a["number"]: a for a in articles}
    html = []
    for p in parts:
        if "text" in p:
            html.append(escape(p["text"]))
        else:
            a = urls[p["cite"]]
            html.append(Markup('<a class="cite" href="{}" target="_blank" rel="noopener" '
                               'title="{}">[{}]</a>').format(a["url"], f'{a["outlet"]}: {a["title"]}',
                                                              p["cite"]))
    return Markup("").join(html)


templates.env.globals["render_parts"] = render_parts


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    stories = briefing()
    return templates.TemplateResponse(request, "briefing.html", {
        "stories": stories, "today": date.today().strftime("%A, %B %-d, %Y")})


@app.get("/api/briefing")
def api_briefing():
    return {"date": date.today().isoformat(), "stories": briefing()}
