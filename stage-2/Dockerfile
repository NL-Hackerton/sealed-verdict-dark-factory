FROM python:3.12-alpine

WORKDIR /app
COPY exposure ./exposure
COPY server.py ./
RUN mkdir -p /data

ENV PORT=8080
EXPOSE 8080

CMD ["python3", "server.py"]
