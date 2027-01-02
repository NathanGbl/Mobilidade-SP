# 004: Container

Module 1, issue 4 of 4. Status: **started on 2027-01-02 without a separate approval**, because Nathan asked to continue and review later. Built on top of issue 003, so its PR must be merged after that one. The tests before the code are skipped, because this issue is configuration only. qa validates the result.

## Goal

On a clean machine, `git clone`, a `.env` file and `docker compose up` start the collector, and it comes back alone after a crash or a restart of the machine.

## Contract

### Image: `Dockerfile`

- Python 3.12, with the exact versions of `uv.lock` and no development tools.
- Runs `python -m mobilidade_sp.collector` as a user that is not `root`, and receives the stop signal from a small first process (`init`), which also makes a stop work in the first moment after the start.
- Contains only what the program needs. It never contains `.env`, `data/`, `.git/` or the tests. `.dockerignore` refuses everything that is not on a short list.
- Base images have a fixed version.

### Service: `compose.yaml`

| Item | Value |
| --- | --- |
| Service name | `collector` |
| Settings | from `.env`, never written in the file |
| Raw data | the folder `./data` of the machine, mounted in the container. The files belong to the user of the machine, so they can be read and deleted without `sudo` |
| User | number 1000 by default, the first user of most Linux machines. `COLLECTOR_UID` and `COLLECTOR_GID` change it. They must never be 0, the number of `root`, and the README says what to do on a machine where the person logs in as `root` |
| First process | `init: true` |
| Restart | `unless-stopped`: after any exit or a restart of the machine, except when a person stops it |
| Time to stop | 3 minutes before Docker kills it |
| Logs | at most 5 files of 10 MB |

`data/` exists after `git clone`, with one tracked file, so that Docker does not create it as `root`. Everything else in it stays out of Git.

### CI

The job `check` also builds the image and proves that the container starts: with no settings, it ends with exit code 1 and a JSON log that names the missing variable. It uses no token and no network call to the API.

### README

How to start, see the logs, stop, update and find the files. It warns that two collectors must not use the same folder, for example the container and the command of issue 003.

## Grain and key

Not applicable. The files are the same as in issue 003.

## Definition of done

- [ ] In a fresh clone with a `.env`, `docker compose up -d` starts the collector, and the files appear in `data/raw`.
- [ ] The files belong to the user of the machine.
- [ ] The container does not run as `root`, and the image has no `.env`, token, data, tests or Git history.
- [ ] `docker compose stop` ends it with exit code 0 (143 in about the first 0.1 second after the start, when nothing is running yet), and it does not start again alone.
- [ ] A crash makes it start again, and the lost time is a `collector_stopped` gap.
- [ ] A removed and created container continues with the same files.
- [ ] The CI job `check` builds the image and passes.
- [ ] The README steps work as written. It says that "Up" does not prove that data is being saved, where to look, and how to recover if `data/` was deleted.

## Decisions to confirm

1. **Restart after a refused token.** In issue 003 the collector stops after 3 refusals. With `unless-stopped`, Docker starts it again at once, so in practice it tries to log in every 2 minutes, about 720 times a day, until a person fixes the token. It recovers alone if the API refused a good token by mistake, and the gaps and logs show the problem. The other choice, staying stopped, makes fewer calls but needs someone to notice.
2. **3 minutes to stop.** A very slow API can need more, up to about 14 minutes. Then Docker kills the program, that snapshot is lost, and the next start records the gap.
3. **The token is in an environment variable of the container.** A person with access to Docker on the machine can read it. A secret manager comes in Module 8.

## Out of scope

- A VM or any cloud resource.
- Publishing the image.
- An alert when the collector stops (Module 7).
