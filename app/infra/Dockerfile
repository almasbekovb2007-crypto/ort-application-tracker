FROM nginx:alpine@sha256:fed7e14be83cbd2661a75cdc5b872d936cf155d46c327084d30b8df19ae88d72
COPY infra/nginx.conf /etc/nginx/conf.d/default.conf
COPY infra/site-locations.conf /etc/nginx/bagyt/site-locations.conf
COPY frontend/ /usr/share/nginx/html/
RUN for asset in /usr/share/nginx/html/*.js /usr/share/nginx/html/*.css /usr/share/nginx/html/*.html; do \
        gzip -c -6 "$asset" > "$asset.gz"; \
    done
