# Risk Radar: a self-contained, offline-capable image. Owner: Shruti (MLOps/DevOps).
# The build generates the synthetic history and trains the model (seed 7), so a fresh `docker compose up`
# needs nothing else.
# No secrets are baked in: ANTHROPIC_API_KEY is optional and only ever passed at run time.

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    RISKRADAR_OFFLINE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN python data/generate_synthetic.py --seed 7 \
    && python -m src.ml.train --seed 7

RUN useradd --create-home --uid 10001 riskradar \
    && mkdir -p outputs data/state \
    && chown -R riskradar:riskradar outputs data/state
USER riskradar

EXPOSE 8000
CMD ["python", "-m", "src.dashboard"]
