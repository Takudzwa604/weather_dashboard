#!/bin/sh
# Starts nginx with HTTPS from the first second, then obtains/renews a real
# Let's Encrypt certificate with Certbot (webroot challenge) in the background.
#   DOMAIN  public hostname pointing at this server (unset = local testing)
#   EMAIL   address for Let's Encrypt expiry notices
set -e
DOMAIN="${DOMAIN:-localhost}"
LIVE="/etc/letsencrypt/live/$DOMAIN"
SELF=/etc/nginx/certs/selfsigned
CUR=/etc/nginx/certs/current

use() { ln -sfn "$1" "$CUR"; }

if [ -f "$LIVE/fullchain.pem" ]; then
  use "$LIVE"
else
  # Temporary self-signed cert so nginx can start and answer the challenge.
  mkdir -p "$SELF"
  [ -f "$SELF/fullchain.pem" ] || openssl req -x509 -nodes -newkey rsa:2048 -days 30 \
    -subj "/CN=$DOMAIN" -keyout "$SELF/privkey.pem" -out "$SELF/fullchain.pem" 2>/dev/null
  use "$SELF"
fi

(
  sleep 5
  if [ "$DOMAIN" != "localhost" ] && [ ! -f "$LIVE/fullchain.pem" ]; then
    echo "certbot: requesting certificate for $DOMAIN"
    if [ -n "$EMAIL" ]; then set -- --email "$EMAIL"; else set -- --register-unsafely-without-email; fi
    if certbot certonly --webroot -w /var/www/certbot -d "$DOMAIN" "$@" \
         --agree-tos --non-interactive; then
      use "$LIVE" && nginx -s reload
    else
      echo "certbot: failed; still serving the self-signed certificate"
    fi
  fi
  while :; do  # certbot only renews within 30 days of expiry
    sleep 43200
    [ -f "$LIVE/fullchain.pem" ] && certbot renew --webroot -w /var/www/certbot --quiet \
      && nginx -s reload
  done
) &

exec nginx -g "daemon off;"
