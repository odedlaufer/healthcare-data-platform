# OHDSI's R tools (DataQualityDashboard, Achilles) in an isolated, pinned image (ADR-003).
# R comes from the rocker image's tag; every R package comes from one dated snapshot of CRAN,
# so a rebuild installs exactly the same versions. The versions installed are printed during
# the build and written to /opt/ohdsi/versions.txt.
FROM rocker/r-ver:4.6.1

# Java for DatabaseConnector (JDBC), and the libraries the packages build against.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        default-jdk-headless libxml2-dev libicu-dev libssl-dev libcurl4-openssl-dev \
    && rm -rf /var/lib/apt/lists/* \
    && R CMD javareconf

ARG CRAN_SNAPSHOT=https://packagemanager.posit.co/cran/__linux__/noble/2026-12-01
RUN Rscript -e "options(repos = c(CRAN = '${CRAN_SNAPSHOT}'), Ncpus = 4L); \
      install.packages(c('DatabaseConnector', 'SqlRender', 'DataQualityDashboard', 'Achilles')); \
      for (p in c('DataQualityDashboard', 'Achilles', 'DatabaseConnector', 'SqlRender')) \
        if (!requireNamespace(p, quietly = TRUE)) stop('not installed: ', p)"

# plumber for the job service Airflow calls (ADR-012), in its own layer so the packages above
# stay cached.
RUN Rscript -e "options(repos = c(CRAN = '${CRAN_SNAPSHOT}'), Ncpus = 4L); \
      install.packages('plumber'); \
      if (!requireNamespace('plumber', quietly = TRUE)) stop('not installed: plumber')"

# The PostgreSQL JDBC driver DatabaseConnector uses, fetched once at build time.
ENV DATABASECONNECTOR_JAR_FOLDER=/opt/jdbc
RUN mkdir -p /opt/jdbc /opt/ohdsi \
    && Rscript -e "DatabaseConnector::downloadJdbcDrivers('postgresql', pathToDriver = '/opt/jdbc')" \
    && Rscript -e "v <- sapply(c('DataQualityDashboard', 'Achilles', 'DatabaseConnector', 'SqlRender', 'plumber'), \
         function(p) as.character(packageVersion(p))); \
         writeLines(paste(names(v), v), '/opt/ohdsi/versions.txt'); print(v)"

COPY run.R jobs.R /opt/ohdsi/
WORKDIR /tmp
ENTRYPOINT ["Rscript", "/opt/ohdsi/run.R"]
