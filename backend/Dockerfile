FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
ARG INSTALL_EXTRAS=dev
RUN python -m pip install --upgrade pip && python -m pip install -e ".[${INSTALL_EXTRAS}]"

EXPOSE 8000

CMD ["uvicorn", "two_stage.api.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
