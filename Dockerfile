FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py schema.sql seed.sql ./
COPY deploy/policy_schema.sql deploy/policy_schema.sql
COPY policies/*.md policies/
COPY policies/*.pdf policies/
RUN mkdir -p /app/.local-tools/embedding-cache && chown -R 65532:65532 /app/.local-tools
USER 65532:65532
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
