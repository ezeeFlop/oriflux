"""Public build identity, used to verify the exact deployment artifact."""

import os

from fastapi import FastAPI


def register_version(app: FastAPI) -> None:
    @app.get("/version", include_in_schema=False)
    async def version() -> dict[str, str]:
        return {"version": "0.3.0", "build_id": os.environ.get("ORIFLUX_BUILD_ID", "development")}
