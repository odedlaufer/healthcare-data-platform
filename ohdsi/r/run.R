# Run the OHDSI Data Quality Dashboard (FR-CDM7) or Achilles (FR-CDM8) on the OMOP CDM.
#
#   docker compose --profile ohdsi run --rm ohdsi dqd
#   docker compose --profile ohdsi run --rm ohdsi achilles
#
# dqd_next checks the vocab_refresh DAG's test build instead: cdm_next against vocab_next,
# into results.dqdashboard_results_next and /output/dqd_next (FR-AF3).
#
# Connects as the platform's admin with the engineer role set for the session, so results are
# owned by engineer and readable through the results schema's default privileges. The
# password is read from the Docker secret, never from the environment or the command line.
# DatabaseConnector evaluates the credentials lazily, in each worker DQD starts, so the
# password is given as the expression that reads the secret, not as a variable a worker
# cannot see.
# Results go to the results schema and to /output (data/ohdsi on the host).

# DatabaseConnector writes its error reports to the working directory, and the job service
# (jobs.R) starts this script from /opt/ohdsi, which the container user cannot write.
setwd("/tmp")

args <- commandArgs(trailingOnly = TRUE)
task <- if (length(args) > 0) args[[1]] else ""
if (!task %in% c("dqd", "dqd_next", "achilles")) stop("usage: run.R dqd | dqd_next | achilles")

connection <- DatabaseConnector::createConnectionDetails(
  dbms = "postgresql",
  server = paste0(Sys.getenv("HDP_PG_HOST", "postgres"), "/healthcare"),
  port = as.integer(Sys.getenv("HDP_PG_PORT", "5432")),
  user = "hdp_admin",
  password = readLines("/run/secrets/postgres_password", warn = FALSE)[[1]],
  extraSettings = "options=-c%20role=engineer"
)
threads <- as.integer(Sys.getenv("OHDSI_THREADS", "1"))
output <- "/output"
cat(readLines("/opt/ohdsi/versions.txt"), sep = "\n")

if (task %in% c("dqd", "dqd_next")) {
  suffix <- if (task == "dqd_next") "_next" else ""
  # DQD 2.9.1 with DatabaseConnector 8 closes its connection twice after writing the results,
  # and the second close fails on the NULL connection. That error is ignored only when this
  # run wrote a results file; any other failure stops the run.
  started <- Sys.time()
  results_file <- file.path(output, task, "dqd_results.json")
  tryCatch(DataQualityDashboard::executeDqChecks(
    connectionDetails = connection,
    cdmDatabaseSchema = paste0("cdm", suffix),
    resultsDatabaseSchema = "results",
    vocabDatabaseSchema = paste0("vocab", suffix),
    cohortDatabaseSchema = paste0("cdm", suffix),
    cdmSourceName = "hdp",
    cdmVersion = "5.4",
    numThreads = threads,
    outputFolder = file.path(output, task),
    outputFile = "dqd_results.json",
    writeToTable = TRUE,
    writeTableName = paste0("dqdashboard_results", suffix),
    verboseMode = FALSE
  ), error = function(e) {
    fresh <- file.exists(results_file) && file.mtime(results_file) >= started
    if (!fresh || !grepl("jConnection", paste(deparse(conditionCall(e)), collapse = ""))) stop(e)
    message("DQD finished; ignored its failed second disconnect: ", conditionMessage(e))
  })
} else {
  Achilles::achilles(
    connectionDetails = connection,
    cdmDatabaseSchema = "cdm",
    resultsDatabaseSchema = "results",
    vocabDatabaseSchema = "vocab",
    sourceName = "hdp",
    cdmVersion = "5.4",
    createIndices = FALSE,
    numThreads = 1,
    outputFolder = file.path(output, "achilles")
  )
}
