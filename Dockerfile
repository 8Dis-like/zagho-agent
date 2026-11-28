FROM python:3.11-slim

WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir .

ENV HABIT_AGENT_CONFIG=/app/config/habit-agent.json
ENV PYTHONUNBUFFERED=1

EXPOSE 8787
CMD ["habit-agent", "serve", "--host", "0.0.0.0", "--port", "8787"]
