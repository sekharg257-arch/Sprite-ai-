---
name: ddgs
description: DDGS | Dux Distributed Global Search A metasearch library that aggregates results from diverse web search services. Table of Contents Docker compose E (Python, 
---
# deedy5/ddgs

- Source: `https://github.com/deedy5/ddgs.git`
- Local path: `13_vendor_reference/ddgs`
- Commit: `8e74959` | License: `MIT`
- Stack: Python, Docker

## Capabilities Summary
DDGS | Dux Distributed Global Search A metasearch library that aggregates results from diverse web search services. Table of Contents Docker compose Endpoint | Method | Description `/search/text` | GET, POST | Text search `/search/images` | GET, POST | Image search `/search/news` | GET, POST | News search `/search/videos` | GET, POST | Video search `/search/books` | GET, POST | Book search `/extract` | GET, POST | Extract content from URL `/health` | GET | Health check `/docs` | GET | Swagger UI `/redoc` | GET | ReDoc documentation Available Tools Tool | Description `search_text` | Web text search `search_images` | Image search `search_news` | News search `search_videos` | Video search `search_books` | Book search `extract_content` | Extract content from a URL Client Configuration For MCP clients like Cursor or Claude Desktop: DDGS function | Available backends text() | `bing`, `brave`, 

Quarantined reference pointer: retrieved lazily via FTS5 so 60+ repos consume <5 MB RAM; never hot-load untrusted code in-process.
