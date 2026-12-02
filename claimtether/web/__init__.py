"""Run the local browser workspace and HTTP API."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from urllib.parse import urlsplit

from claimtether.corpus import Corpus
from claimtether.correction import CorrectionNotice, build_impact_report, corpus_from_payload, load_corrections
from claimtether.discovery import LocalAdapter
from claimtether.publication import export_review
from claimtether.review import Conflict, Missing, Workspace


ROOT = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).resolve().with_name("assets")


def ad_hoc_impact(workspace, body):
    """Compute an impact report from an inline correction package.

    Body shape: ``{"corrections": [notice, ...], "corpus": <studies.json object>}``
    (``studies`` is accepted as an alias for ``corpus``; a single ``correction``
    or a bare notice object is also accepted).  Nothing is persisted.
    """
    raw_notices = body.get("corrections")
    if raw_notices is None and body.get("correction") is not None:
        raw_notices = [body["correction"]]
    if raw_notices is None and ("study" in body or "new_effect" in body):
        raw_notices = [body]
    if not isinstance(raw_notices, list) or not raw_notices:
        raise ValueError("provide at least one correction notice")
    notices = [CorrectionNotice.from_dict(item) for item in raw_notices]
    payload = body.get("corpus", body.get("studies"))
    corpus = corpus_from_payload(payload) if payload is not None else workspace.corpus
    return build_impact_report(
        workspace.list_reviews(),
        contexts=[(notice, corpus) for notice in notices],
    )


def handler_for(workspace):
    class Handler(BaseHTTPRequestHandler):
        def send_body(self, status, content_type, body, filename=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if filename is not None:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def json_response(self, status, data, filename=None):
            encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_body(status, "application/json; charset=utf-8", encoded, filename)

        def read_body(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 200000:
                raise ValueError("invalid request body length")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            return data

        def route(self, method):
            parsed = urlsplit(self.path)
            url = parsed.path
            parts = url.strip("/").split("/")
            query = dict(item.split("=", 1) for item in parsed.query.split("&") if "=" in item)
            if method == "GET":
                assets = {"/": ("index.html", "text/html"), "/workbench.js": ("workbench.js", "text/javascript"),
                          "/style.css": ("style.css", "text/css")}
                if url in assets:
                    name, media_type = assets[url]
                    self.send_body(200, f"{media_type}; charset=utf-8", (ASSETS / name).read_bytes())
                    return
                if url == "/api/editions":
                    self.json_response(200, workspace.corpus.catalog())
                    return
                if url == "/api/reviews":
                    self.json_response(200, {"reviews": workspace.review_summaries()})
                    return
                if url == "/api/corrections":
                    self.json_response(200, {"corrections": workspace.list_corrections()})
                    return
                if url == "/api/impact":
                    self.json_response(200, workspace.impact_report(
                        correction_id=query.get("correction") or None))
                    return
                if len(parts) == 3 and parts[:2] == ["api", "manuscripts"]:
                    self.json_response(200, workspace.get(parts[2]))
                    return
                if len(parts) == 4 and parts[:2] == ["api", "reviews"] and parts[3] == "export":
                    payload = export_review(workspace, parts[2])
                    self.json_response(200, payload, f'{payload["id"]}.json')
                    return
            elif url == "/api/manuscripts":
                self.json_response(201, workspace.create(self.read_body().get("source")))
                return
            elif url == "/api/corrections":
                body = self.read_body()
                notice_data = body.get("notice", body)
                record = workspace.register_correction(
                    notice_data, body.get("studies", body.get("corpus")))
                self.json_response(201, record)
                return
            elif url == "/api/impact":
                body = self.read_body()
                self.json_response(200, ad_hoc_impact(workspace, body))
                return
            elif len(parts) == 6 and parts[:2] == ["api", "manuscripts"] and parts[3] == "claims":
                key, claim, action = parts[2], parts[4], parts[5]
                if action in {"scope", "check", "review"}:
                    body = self.read_body()
                    expected = body.get("revision")
                    if action == "scope":
                        result = workspace.configure(key, claim, expected, body)
                    elif action == "check":
                        result = workspace.check(key, claim, expected, body.get("pins", {}))
                    else:
                        result = workspace.decide(key, claim, expected, body)
                    self.json_response(200, result)
                    return
            raise Missing("unknown route")

        def dispatch(self, method):
            try:
                self.route(method)
            except Conflict as exc:
                self.json_response(409, {"error": str(exc)})
            except Missing as exc:
                self.json_response(404, {"error": str(exc)})
            except ValueError as exc:
                self.json_response(400, {"error": str(exc)})

        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

    return Handler


def main():
    parser = argparse.ArgumentParser(description="ClaimTether local evidence review")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db", type=Path, default=Path("claimtether.sqlite3"))
    parser.add_argument("--corpus", type=Path, default=ROOT / "fixtures" / "studies.json")
    parser.add_argument("--corrections", type=Path, default=None,
                        help="JSON file with correction notices for impact analysis and the sign-off gate")
    args = parser.parse_args()
    seed_corrections = load_corrections(args.corrections) if args.corrections else ()
    workspace = Workspace(args.db, Corpus.load(args.corpus), LocalAdapter(),
                          seed_corrections=seed_corrections)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(workspace)) as server:
        print(f"ClaimTether on http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
