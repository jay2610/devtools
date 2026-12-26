# Strandly's own sandbox image (../../sandbox) plus an SSH server, which is how the agent reaches it.
FROM base
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-server \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_* \
    && usermod -p '*' sandbox \
    && install -d -o sandbox -g sandbox /sandbox-key
COPY --chmod=755 serve.sh /opt/strandly/serve.sh
USER sandbox
EXPOSE 2222
CMD ["/opt/strandly/serve.sh"]
