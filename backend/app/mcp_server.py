"""MCP server placeholder. CloudFront sends /mcp here; bearer key check comes later."""
from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI()


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
def mcp() -> JSONResponse:
    return JSONResponse({"error": "not implemented yet"}, status_code=501)
