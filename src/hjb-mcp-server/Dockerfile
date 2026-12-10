FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hjb_mcp_server ./hjb_mcp_server
ENV PYTHONUNBUFFERED=1
CMD ["python", "-m", "hjb_mcp_server"]
