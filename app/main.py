from fastapi import FastAPI

app = FastAPI(title="Tomato Live")


@app.get("/health", tags=["Health"])
async def health_check() -> dict[str, str]:
    return {"status": "ok"}
