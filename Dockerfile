FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY allmachine ./allmachine
USER 1000:1000
EXPOSE 8790
ENTRYPOINT ["python", "-m", "allmachine", "server", "/config/server.toml", "--bind", "0.0.0.0", "--db", "/state/jobs.sqlite"]
