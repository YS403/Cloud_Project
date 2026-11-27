# One image for every service: the command chosen in docker-compose.yml (or Kubernetes later)
# decides whether a container runs as an agent, the orchestrator or the web server.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd --create-home story
USER story
