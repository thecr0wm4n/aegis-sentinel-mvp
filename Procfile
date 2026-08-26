# Procfile — AEGIS Sentinel all-in-one launcher
# Use with: npx concurrently --names "API,UI,ST" --prefix-colors "cyan,blue,magenta" ...
# Or just run: npm run dev (from aegis-sentinel-mvp/)

api:      .venv/Scripts/uvicorn src.api.main:app --reload --port 8000
frontend: cd frontend && npm run dev
streamlit: .venv/Scripts/python -m streamlit run src/ui/app.py --server.port 8501 --server.headless true
