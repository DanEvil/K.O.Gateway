FROM alpine:3.20

# Latest Xray-core from the official release. Pin with --build-arg XRAY_VERSION=v25.x.y
# when a specific build is required.
ARG XRAY_VERSION=latest

RUN apk add --no-cache ca-certificates curl unzip gettext \
    && if [ "$XRAY_VERSION" = "latest" ]; then \
         url="https://github.com/XTLS/Xray-core/releases/latest/download/Xray-linux-64.zip"; \
       else \
         url="https://github.com/XTLS/Xray-core/releases/download/${XRAY_VERSION}/Xray-linux-64.zip"; \
       fi \
    && curl -fsSL "$url" -o /tmp/xray.zip \
    && unzip -j /tmp/xray.zip xray -d /usr/local/bin \
    && chmod 0755 /usr/local/bin/xray \
    && rm -f /tmp/xray.zip \
    && xray version

COPY config.template.json /etc/xray/config.template.json

# Yandex Serverless routes public ingress to 8080.
EXPOSE 8080

# Yandex passes the relay credentials as container environment variables.
# envsubst renders the template, then the NL port is normalised to a JSON number
# because Xray rejects a quoted uint16.
CMD ["/bin/sh", "-c", "envsubst < /etc/xray/config.template.json | sed -E 's/(\"port\": )\"([0-9]+)\"/\\1\\2/' > /etc/xray/config.json && exec /usr/local/bin/xray run -c /etc/xray/config.json"]
