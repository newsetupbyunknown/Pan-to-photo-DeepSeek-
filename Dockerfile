# Official Playwright Python image (comes with Chromium installed)
FROM mcr.microsoft.com/playwright/python:v1.41.0-jammy

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Expose port (Render/Railway automatic PORT deta hai)
ENV PORT=8080
EXPOSE 8080

CMD ["python", "app.py"]
