import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from auth.router import router as auth_router
from cloud.router import router as cloud_router
from jobs.router import router as jobs_router
from voicechat.router import router as voicechat_router
from scheduler.worker import scheduler_lifespan

app = FastAPI(
    title="Job Broker API",
    docs_url="/docs",
    openapi_url="/openapi.json",
    version="0.0.1",
    lifespan=scheduler_lifespan,
)

# Allowed frontend origins
origins = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8080",
    "https://job-broker-client-vue.vercel.app",
    "https://scheduler.codewalk.in"
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health_check():
    return {"message": "API is healthy"}


app.include_router(auth_router, prefix="")
app.include_router(cloud_router, prefix="")
app.include_router(jobs_router, prefix="")
app.include_router(voicechat_router, prefix="")

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)