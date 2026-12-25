FROM python:3.12-slim
WORKDIR /srv
COPY app app
COPY config config
ENV DB_PATH=/data/ndr.db PYTHONUNBUFFERED=1
RUN mkdir /data
EXPOSE 8000
CMD ["python","-m","app.server"]
