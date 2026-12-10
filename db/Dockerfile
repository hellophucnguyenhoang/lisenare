# Start with pgvector already pre-installed
FROM pgvector/pgvector:1.0.0-pg16-trixie

# Install PGroonga on top of the pgvector image
# https://pgroonga.github.io/install/debian.html#install-on-trixie
ENV POSTGRESQL_VERSION=16
RUN \
    apt update && \
    apt install -y -V lsb-release wget && \
    wget https://apache.jfrog.io/artifactory/arrow/debian/apache-arrow-apt-source-latest-$(lsb_release --codename --short).deb && \
    apt install -y -V ./apache-arrow-apt-source-latest-$(lsb_release --codename --short).deb && \
    rm apache-arrow-apt-source-latest-$(lsb_release --codename --short).deb && \
    wget https://packages.groonga.org/debian/groonga-apt-source-latest-$(lsb_release --codename --short).deb && \
    apt install -y -V ./groonga-apt-source-latest-$(lsb_release --codename --short).deb && \
    rm groonga-apt-source-latest-$(lsb_release --codename --short).deb && \
    apt update && \
    apt install -y -V \
    postgresql-${POSTGRESQL_VERSION}-pgdg-pgroonga \
    # groonga-tokenizer-mecab \
    # groonga-plugin-language-model \
    # groonga-normalizer-mysql \
    # groonga-token-filter-stem \
    && \
    apt clean && \
    rm -rf /var/lib/apt/lists/*

COPY init-db.sh /docker-entrypoint-initdb.d/init-db.sh
RUN chmod +x /docker-entrypoint-initdb.d/init-db.sh
