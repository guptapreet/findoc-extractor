"""Checks a running copy from the outside. Uses no model calls, but uses up this address's uploads for an hour.

    .venv/bin/python -m scripts.check_deploy https://your-app.onrender.com
"""
import sys

import httpx


def main(url: str) -> bool:
    results = []

    def check(name: str, passed: bool) -> None:
        results.append(passed)
        print("ok  " if passed else "FAIL", name)

    with httpx.Client(base_url=url, timeout=90) as client:  # a sleeping free server needs about a minute
        health = client.get("/healthz").json()
        check("healthy", health["status"] == "ok")
        check("model key is set", health["model_key"] == "set")
        home = client.get("/")
        check("security headers", "content-security-policy" in home.headers)
        if url.startswith("https"):
            check("cookie only over https (FINDOC_HTTPS=1)", "Secure" in home.headers["set-cookie"])

        # Every upload claims to come from a different address. The server must see through that and still
        # reach its limit. The files are not real documents, so the model is never called.
        statuses = [client.post("/documents", files={"file": ("x.txt", b"not a document")},
                                headers={"X-Forwarded-For": f"203.0.113.{n}"}).status_code for n in range(1, 31)]
        check("upload limit can't be avoided with a made-up address", statuses[0] in (415, 429) and statuses[-1] == 429)
    return all(results)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(0 if main(sys.argv[1].rstrip("/")) else 1)
