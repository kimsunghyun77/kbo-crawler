FROM python:3.12-slim

ENV TZ=Asia/Seoul
RUN apt-get update && apt-get install -y wget tzdata unzip gnupg2

RUN wget -q https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb && \
    apt-get install -y ./google-chrome-stable_current_amd64.deb && \
    rm google-chrome-stable_current_amd64.deb && \
    apt-get clean

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY crawler.league.py .

CMD ["python", "crawler.league.py"]
