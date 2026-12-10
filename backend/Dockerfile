FROM python:3.14-slim

WORKDIR /app

# pyproject.toml's cooldown doesn't cover uv itself, so apply the same 3 days here.
RUN pip install --no-cache-dir --uploaded-prior-to P3D uv

COPY pyproject.toml uv.lock ./

RUN uv sync --frozen

COPY . .

EXPOSE 8005

CMD ["uv", "run", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8005"]
