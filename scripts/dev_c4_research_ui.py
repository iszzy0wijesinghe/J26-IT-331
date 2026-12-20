"""Read-only local UI proxy for C4 research monitoring."""

import os
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

ROOT = Path(__file__).resolve().parents[1]

C4_TARGET = "http://127.0.0.1:8012"

C4_ROUTES = {
    "/api/v1/c4/monitoring/summary",
    "/api/v1/bootstrap/evidence/security",
    "/api/v1/bootstrap/evidence/c4",
    "/api/v1/bootstrap/evidence/security-alerts",
    "/api/v1/bootstrap/evidence/rejections",
}

MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req, fp, code, msg, headers, newurl
    ):
        return None


def build_proxy_app(
    core_target: str,
    monitoring_token: str,
) -> FastAPI:

    parsed = urlsplit(core_target)

    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Loopback Core API target required")

    if len(monitoring_token) < 32:
        raise ValueError("Research monitoring token required")

    app = FastAPI(
        title="GeoNex C4 Research UI Proxy",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost"],
    )

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        NoRedirect(),
    )

    @app.get("/api/{path:path}")
    def proxy_api(path: str, request: Request):
        route = f"/api/{path}"

        headers = {"Accept": "application/json"}

        if route in C4_ROUTES:
            target = C4_TARGET

            headers["Authorization"] = (
                f"Bearer {monitoring_token}"
            )

        elif (
            route.startswith("/api/v1/c4/")
            or route.startswith("/api/v1/telemetry/ingest")
            or not route.startswith("/api/v1/")
        ):
            raise HTTPException(
                status_code=404,
                detail="Route unavailable in read-only research UI",
            )

        else:
            target = core_target.rstrip("/")

        query = request.url.query

        url = target + route

        if query:
            url += "?" + query

        upstream = urllib.request.Request(
            url,
            headers=headers,
            method="GET",
        )

        try:
            with opener.open(upstream, timeout=15) as result:
                payload = result.read(MAX_RESPONSE_BYTES + 1)

                if len(payload) > MAX_RESPONSE_BYTES:
                    raise HTTPException(
                        status_code=502,
                        detail="Upstream response too large",
                    )

                return Response(
                    content=payload,
                    status_code=result.status,
                    media_type="application/json",
                    headers={"Cache-Control": "no-store"},
                )

        except urllib.error.HTTPError as error:
            return Response(
                content=error.read(MAX_RESPONSE_BYTES),
                status_code=error.code,
                media_type="application/json",
                headers={"Cache-Control": "no-store"},
            )

        except (urllib.error.URLError, OSError, ValueError):
            raise HTTPException(
                status_code=502,
                detail="Local API unavailable",
            ) from None

    app.mount(
        "/web",
        StaticFiles(
            directory=ROOT / "web",
            html=True,
        ),
        name="web",
    )

    return app


def main() -> None:
    app = build_proxy_app(
        os.getenv(
            "GEONEX_UI_API_TARGET",
            "http://127.0.0.1:8000",
        ),
        os.environ["GEONEX_C4_RESEARCH_MONITOR_TOKEN"],
    )

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8013,
    )


if __name__ == "__main__":
    main()
