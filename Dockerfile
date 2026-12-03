# Use the correct Playwright image that matches your pip package version
FROM mcr.microsoft.com/playwright/python:v1.65.3-jammy

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PORT=8080
EXPOSE 8080

CMD ["python", "app.py"]
