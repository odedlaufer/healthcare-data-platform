# Job service for Airflow (ADR-012): runs run.R's dqd, dqd_next or achilles on request and answers when
# the job has finished, so Airflow needs no Docker access. The caller sends the token from the
# Docker secret ohdsi_job_token as a bearer token. The service is on the Compose network only
# (no published port), and runs one request at a time, so jobs never overlap.
#
# Started by docker-compose.yml (service ohdsi-jobs):
#   Rscript -e "plumber::pr_run(plumber::pr('/opt/ohdsi/jobs.R'), host = '0.0.0.0', port = 8787)"

token <- readLines("/run/secrets/ohdsi_job_token", warn = FALSE)[[1]]
tasks <- c("dqd", "dqd_next", "achilles")

#* The service is up.
#* @get /health
#* @serializer unboxedJSON
function() {
  list(status = "ok")
}

#* Run one task to completion: 200 when it succeeded, 500 when it failed.
#* @post /run/<task>
#* @serializer unboxedJSON
function(task, req, res) {
  if (!identical(req$HTTP_AUTHORIZATION, paste("Bearer", token))) {
    res$status <- 401
    return(list(error = "unauthorised"))
  }
  if (!task %in% tasks) {
    res$status <- 404
    return(list(error = paste("unknown task:", task)))
  }
  started <- Sys.time()
  message("job ", task, " started")
  exit_status <- system2("Rscript", c("/opt/ohdsi/run.R", task))
  seconds <- round(as.numeric(difftime(Sys.time(), started, units = "secs")))
  message("job ", task, " finished: exit status ", exit_status, " after ", seconds, " s")
  if (exit_status != 0) res$status <- 500
  list(task = task, exit_status = exit_status, seconds = seconds)
}
