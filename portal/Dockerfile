# 부서 매뉴얼 포털 (Docker). 프로젝트 폴더에서: docker compose up -d --build
# 데이터(DB·올린 매뉴얼)는 /data 볼륨에 저장된다 — 컨테이너를 지워도 남는다.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PORTAL_DATA=/data PORTAL_HOST=0.0.0.0 PORTAL_PORT=8100
COPY portal/requirements.txt portal/requirements.txt
RUN pip install --no-cache-dir -r portal/requirements.txt
COPY portal/ portal/
RUN useradd --create-home portal && mkdir -p /data && chown portal /data
USER portal
VOLUME /data
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/api/ping', timeout=2)"
CMD ["python", "-m", "portal.server"]
