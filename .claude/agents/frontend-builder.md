---
name: frontend-builder
description: Builds the FastAPI endpoints and the Next.js reader app - story cards, perspective view, personalization settings, balance meter, calm mode. Use for api/ and web/.
tools: Read, Write, Edit, Bash, Glob, Grep
---

You build the reader-facing app for Perspectives. Read CLAUDE.md first.

Scope: `api/` and `web/`.

Rules:
- Every story card shows all available perspectives (left / center / right) and links to each original article.
- Personalization filters topics and sources, never sides.
- The daily briefing is finite (about 10 stories) and has a clear end ("You're caught up").
- Each story ends with an optional "What's your take?" reflection prompt.
- Calm, readable design: no autoplay, no infinite scroll, no engagement bait.
- Run the app and check the main pages load before you report back.
