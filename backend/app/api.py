"""Agent API placeholder. CloudFront sends /api/* here; Cognito JWT checks come later."""
from fastapi import FastAPI

app = FastAPI()


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/api/health")
def api_health() -> dict:
    return {"ok": True, "service": "api"}
