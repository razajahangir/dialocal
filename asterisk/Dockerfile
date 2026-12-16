# Asterisk 20 (Ubuntu 24.04 packages) with AudioSocket support.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends asterisk asterisk-modules gettext-base ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 # Start from a clean config dir: only the files in ./config are used.
 && rm -rf /etc/asterisk/* \
 && mkdir -p /etc/asterisk/templates /var/run/asterisk \
 && chown -R asterisk:asterisk /etc/asterisk /var/run/asterisk /var/log/asterisk /var/lib/asterisk /var/spool/asterisk

COPY config/ /etc/asterisk/templates/
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
