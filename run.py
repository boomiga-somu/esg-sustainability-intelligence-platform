import os, sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import uvicorn
if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    print(f"\n  ESG Sustainability Intelligence Platform -> http://localhost:{port}\n")
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=port, reload=False)
