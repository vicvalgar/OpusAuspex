FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
COPY prompts ./prompts
COPY schemas ./schemas
COPY profiles ./profiles

RUN pip install --no-cache-dir -e .

EXPOSE 8000

CMD ["python", "-m", "workia", "demo", "--puerto", "8000"]
