FROM python:3.13-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home --uid 10001 bagyt
COPY . .
RUN chmod +x /app/entrypoint.sh && chown -R bagyt:bagyt /app
USER bagyt
EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
