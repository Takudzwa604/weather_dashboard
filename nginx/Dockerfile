# nginx reverse proxy with Certbot (Let's Encrypt) built in.
FROM nginx:1.27-alpine
RUN apk add --no-cache certbot openssl
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY entrypoint.sh /entrypoint.sh
# strip Windows line endings in case the file was edited on Windows
RUN tr -d '\r' < /entrypoint.sh > /e.sh && mv /e.sh /entrypoint.sh \
    && chmod +x /entrypoint.sh && mkdir -p /var/www/certbot /etc/nginx/certs
EXPOSE 80 443
ENTRYPOINT ["/entrypoint.sh"]
