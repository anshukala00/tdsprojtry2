# Use lightweight Python image
FROM python:3.12-slim

# Prevent Python from buffering output (helps with logs)
ENV PYTHONUNBUFFERED=1

# Install git (important for your app)
RUN apt-get update && apt-get install -y git && apt-get clean

# Set working directory
WORKDIR /app

# Copy everything
COPY . .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Expose port for FastAPI
EXPOSE 7860

# Copy and enable startup script which configures git identity and HOME
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh

# Run startup script (it starts uvicorn)
CMD ["/app/start.sh"]