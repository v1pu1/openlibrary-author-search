import csv
import io
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import requests
from flask import Flask, render_template, request, Response

app = Flask(__name__)

OPENLIB_BASE = "https://openlibrary.org"
SEARCH_WORKS_URL = f"{OPENLIB_BASE}/search.json"
SEARCH_AUTHORS_URL = f"{OPENLIB_BASE}/search/authors.json"
COVERS_BASE = "https://covers.openlibrary.org"


@dataclass
class BookRow:
    author_name: str
    title: str
    published_year: str
    cover_url: str
    description: str


def safe_get_json(session: requests.Session, url: str, params: Optional[dict] = None, timeout: int = 15) -> Dict[str, Any]:
    try:
        r = session.get(url, params=params, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"API request failed: {e}") from e
    except ValueError as e:
        raise RuntimeError("API returned invalid JSON.") from e


def cover_url(cover_i: Optional[int], size: str = "L") -> str:
    if not cover_i:
        return ""
    return f"{COVERS_BASE}/b/id/{cover_i}-{size}.jpg"


def extract_description(work_json: Dict[str, Any]) -> str:
    d = work_json.get("description")
    if not d:
        return ""
    if isinstance(d, str):
        return d.strip()
    if isinstance(d, dict) and isinstance(d.get("value"), str):
        return d["value"].strip()
    return ""


def normalize_work_key_to_work_json_url(key: str) -> Optional[str]:
    """
    Search API doc examples show key can be:
      - "OL27448W"  (work OLID)
      - "/works/OL166894W" (path)
    Work JSON endpoint is: /works/<OLID>.json
    """
    if not key or not isinstance(key, str):
        return None
    if key.startswith("/works/"):
        olid = key.split("/works/")[-1].strip("/")
        return f"{OPENLIB_BASE}/works/{olid}.json" if olid else None
    if key.startswith("OL") and key.endswith("W"):
        return f"{OPENLIB_BASE}/works/{key}.json"
    return None


def find_author_olid(session: requests.Session, author_name: str) -> Optional[Tuple[str, str]]:
    """
    Uses /search/authors.json?q=<name> to get best match author key.
    Returns (author_display_name, author_olid) e.g. ("Mark Twain", "OL18319A")
    """
    data = safe_get_json(
        session,
        SEARCH_AUTHORS_URL,
        params={"q": author_name, "limit": 5},
    )
    docs = data.get("docs", []) or []
    if not docs:
        return None

    # simple "best match": first result
    top = docs[0]
    name = (top.get("name") or "").strip() or author_name
    key = (top.get("key") or "").strip()  # typically "/authors/OLxxxxA"
    if key.startswith("/authors/"):
        olid = key.split("/authors/")[-1].strip("/")
        if olid:
            return (name, olid)

    # fallback: sometimes OLID appears directly
    if isinstance(key, str) and key.startswith("OL") and key.endswith("A"):
        return (name, key)

    return None


def fetch_books_by_author(author: str, limit: int = 20, page: int = 1, sort: str = "", lang: str = "", include_description: bool = True) -> Tuple[str, List[BookRow], int]:
    """
      1) /search/authors.json?q=<author> -> author OLID
      2) /search.json?q=author_key:<OLID>&fields=...&page=...&limit=...&sort=...&lang=...
    Returns: (resolved_author_name, rows, num_found)
    """
    author = (author or "").strip()
    if not author:
        raise ValueError("Please enter an author name.")

    limit = max(1, min(int(limit), 100))
    page = max(1, int(page))

    with requests.Session() as session:
        session.headers.update({"User-Agent": "openlibrary-flask-demo/1.1 (assignment)"})

        author_match = find_author_olid(session, author)
        if not author_match:
            return (author, [], 0)

        resolved_author_name, author_olid = author_match

        # Use Solr query via q param (as per docs)
        q = f"author_key:{author_olid}"

        params = {
            "q": q,
            "page": page,          # page starts at 1
            "limit": limit,        # page size
            "fields": "key,title,author_name,first_publish_year,cover_i",
        }

        if sort:
            params["sort"] = sort  # e.g. new, old, random, key (docs)
        if lang:
            params["lang"] = lang  # influences preferred editions

        data = safe_get_json(session, SEARCH_WORKS_URL, params=params)
        docs = data.get("docs", []) or []
        num_found = int(data.get("num_found", 0) or 0)

        # Bonus: fetch description from work endpoint
        work_cache: Dict[str, str] = {}
        rows: List[BookRow] = []

        for doc in docs:
            title = (doc.get("title") or "").strip()
            year = doc.get("first_publish_year")
            year_str = str(year) if year is not None else ""
            c_i = doc.get("cover_i")
            key = doc.get("key")

            # Prefer resolved author name; doc author_name may be list
            doc_authors = doc.get("author_name") or []
            display_author = resolved_author_name
            if isinstance(doc_authors, list) and doc_authors:
                display_author = doc_authors[0] or resolved_author_name

            desc = ""
            if include_description:
                work_url = normalize_work_key_to_work_json_url(key)
                if work_url:
                    if work_url in work_cache:
                        desc = work_cache[work_url]
                    else:
                        time.sleep(0.08)  # be polite
                        work_json = safe_get_json(session, work_url)
                        desc = extract_description(work_json)
                        work_cache[work_url] = desc

            rows.append(
                BookRow(
                    author_name=display_author,
                    title=title,
                    published_year=year_str,
                    cover_url=cover_url(c_i),
                    description=desc,
                )
            )

        return (resolved_author_name, rows, num_found)


def rows_to_csv(rows: List[BookRow]) -> str:
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Author Name", "Title", "Published Year", "Cover URL", "Description"])
    for r in rows:
        writer.writerow([r.author_name, r.title, r.published_year, r.cover_url, r.description])
    return output.getvalue()


@app.get("/")
def index():
    return render_template(
        "index.html",
        rows=None,
        error=None,
        author="",
        limit=20,
        page=1,
        num_found=0,
        resolved_author="",
        sort="",
        lang="",
        include_description=True,
    )


@app.get("/search")
def search():
    author = request.args.get("author", "").strip()
    limit = request.args.get("limit", "20").strip()
    page = request.args.get("page", "1").strip()
    sort = request.args.get("sort", "").strip()
    lang = request.args.get("lang", "").strip()
    include_description = request.args.get("include_description", "1") == "1"

    try:
        limit_int = int(limit)
    except ValueError:
        limit_int = 20
    try:
        page_int = int(page)
    except ValueError:
        page_int = 1

    try:
        resolved_author, rows, num_found = fetch_books_by_author(
            author,
            limit=limit_int,
            page=page_int,
            sort=sort,
            lang=lang,
            include_description=include_description,
        )

        error = None
        if author and num_found == 0:
            error = f'No results found for author "{author}". Try a different spelling.'

        return render_template(
            "index.html",
            rows=rows,
            error=error,
            author=author,
            resolved_author=resolved_author,
            limit=max(1, min(limit_int, 100)),
            page=max(1, page_int),
            num_found=num_found,
            sort=sort,
            lang=lang,
            include_description=include_description,
        )
    except Exception as e:
        return render_template(
            "index.html",
            rows=None,
            error=str(e),
            author=author,
            resolved_author="",
            limit=max(1, min(limit_int, 100)),
            page=max(1, page_int),
            num_found=0,
            sort=sort,
            lang=lang,
            include_description=include_description,
        )


@app.get("/download")
def download():
    author = request.args.get("author", "").strip()
    limit = request.args.get("limit", "20").strip()
    page = request.args.get("page", "1").strip()
    sort = request.args.get("sort", "").strip()
    lang = request.args.get("lang", "").strip()
    include_description = request.args.get("include_description", "1") == "1"

    try:
        limit_int = int(limit)
    except ValueError:
        limit_int = 20
    try:
        page_int = int(page)
    except ValueError:
        page_int = 1

    resolved_author, rows, _ = fetch_books_by_author(
        author,
        limit=limit_int,
        page=page_int,
        sort=sort,
        lang=lang,
        include_description=include_description,
    )

    csv_text = rows_to_csv(rows)
    filename = (resolved_author or author or "author").replace(" ", "_").replace("/", "_")

    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}_books_p{page_int}.csv"'},
    )


if __name__ == "__main__":
    app.run(debug=True)
