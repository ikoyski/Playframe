FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html /usr/share/nginx/html/index.html
COPY privacy.html /usr/share/nginx/html/privacy.html
COPY terms.html /usr/share/nginx/html/terms.html
COPY assets /usr/share/nginx/html/assets
COPY robots.txt /usr/share/nginx/html/robots.txt
EXPOSE 8080
