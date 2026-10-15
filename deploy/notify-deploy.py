#!/usr/bin/env python3
"""Webhook/annotation transport without secrets in process arguments or logs."""

import datetime
import json
import os
import sys
import urllib.request


def post(url, payload=None, key=None):
    if not url.startswith("https://"):
        raise ValueError("HTTPS required")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = json.dumps(payload or {}).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    with urllib.request.build_opener(NoRedirect).open(request, timeout=60) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError("non-success response")


if __name__ == "__main__":
    try:
        if sys.argv[1] == "webhook":
            post(os.environ["PORTAINER_WEBHOOK"])
            print("Portainer webhook accepted")
        else:
            key = os.environ.get("ORIFLUX_ANNOTATE_KEY", "")
            project = os.environ.get("ORIFLUX_ANNOTATE_PROJECT", "")
            if key and project:
                if not key.startswith("ofx_ann_"):
                    raise ValueError("annotation key required")
                base = os.getenv(
                    "ORIFLUX_ANNOTATE_URL", "https://api.oriflux.sponge-theory.dev"
                )
                post(
                    base + "/api/v1/projects/" + project + "/annotations",
                    {
                        "kind": "release",
                        "text": "deploy " + os.environ["BUILD_ID"],
                        "happened_at": datetime.datetime.now(datetime.UTC).isoformat(),
                    },
                    key,
                )
                print("Release annotation posted")
    except Exception:
        print(
            "Deployment request failed; check configuration and remote service status.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
