FROM python:3.11-slim
RUN pip install --no-cache-dir pypylon==26.10 numpy
COPY probe.py /probe.py
CMD ["python", "/probe.py"]
