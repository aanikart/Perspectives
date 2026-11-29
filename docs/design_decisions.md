# Design decisions with an ethical angle

- Ingest: for NYT we store only headline, abstract, URL, date and section (body is always NULL); full article text is stored only from the Guardian's official Open Platform API, which permits it for non-commercial use. We never scrape publisher pages.
