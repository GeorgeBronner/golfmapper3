FROM python:3.14-slim

WORKDIR /app

# pyproject.toml's cooldown doesn't cover uv itself, so apply the same 3 days here.
# P3D needs pip 26.1+, which an older cached base image may not have.
RUN pip install --no-cache-dir "pip>=26.1" \
    && pip install --no-cache-dir --uploaded-prior-to P3D uv

COPY pyproject.toml uv.lock ./

RUN uv sync --frozen

COPY . .

EXPOSE 8005

CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8005"]
