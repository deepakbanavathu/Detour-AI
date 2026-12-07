# Moving an existing installation to the Akrid DetourAI names

The product is presented as **Akrid DetourAI**. Its database, Compose project, containers, network and data volumes
are named `akrid_detourai`. An installation made before this change has a database called `detour` and a project called
`detourai`. A fresh installation needs none of this: `docker compose up -d` creates everything under the new names.

What does not change: the database login (`detour`), the schemas inside the database, the environment variable names,
and the text of the messages riders receive.

These steps were carried out once, on a development machine with a full Hyderabad import (1.8 GB, under a minute for
the copy). They have not been run on a deployed server. Read them through first, and take a backup you have restored
at least once before you start.

## Before you start

- Pull the code that contains this file. From then on a plain `docker compose` command means the project
  `akrid_detourai`, because `docker-compose.yml` now names it. The old stack is still reachable with `-p detourai`.
- Pick a quiet time. Alerts and route pages are unavailable from step 1 until step 5.
- Check free disk: you need the size of the old data volume again (`docker system df -v`).

## Steps

1. Stop the old stack. Its containers and volumes stay.

   ```
   docker compose -p detourai stop
   ```

2. Create the new volumes with the labels Compose expects, and copy the data. The old volumes are mounted read-only.

   ```
   docker volume create --label com.docker.compose.project=akrid_detourai --label com.docker.compose.volume=dbdata akrid_detourai_dbdata
   docker volume create --label com.docker.compose.project=akrid_detourai --label com.docker.compose.volume=rpdata akrid_detourai_rpdata
   docker run --rm --user 0 --entrypoint sh \
     -v detourai_dbdata:/from_db:ro -v akrid_detourai_dbdata:/to_db \
     -v detourai_rpdata:/from_rp:ro -v akrid_detourai_rpdata:/to_rp \
     detourai-db -c "cp -a /from_db/. /to_db/ && cp -a /from_rp/. /to_rp/"
   ```

3. Start only the database of the new project.

   ```
   docker compose up -d --build db
   ```

4. Rename the database. Nothing else may be connected, so connections are closed and refused for the moment it takes.

   ```
   docker compose exec -T db psql -U detour -d postgres -v ON_ERROR_STOP=1 \
     -c "ALTER DATABASE detour WITH ALLOW_CONNECTIONS false" \
     -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'detour' AND pid <> pg_backend_pid()" \
     -c "ALTER DATABASE detour RENAME TO akrid_detourai" \
     -c "ALTER DATABASE akrid_detourai WITH ALLOW_CONNECTIONS true"
   docker compose exec -T db bash /migrate.sh
   ```

5. Check, then start the rest.

   ```
   docker compose exec -T db psql -U detour -d akrid_detourai -c "SELECT count(*) FROM net.edge" -c "SELECT max(filename) FROM meta.migration"
   docker compose up -d --build
   curl -s http://127.0.0.1:8080/healthz
   ```

   The edge count must be what it was before, and `/healthz` must answer `"ok": true`.

6. Anything outside this repository that names the database must follow: a `DATABASE_URL` set in `.env` or in a
   scheduler, a backup job, a monitoring check, a tunnel or proxy that refers to a container by its old name.

## The way back

Until you remove them, the old containers and volumes are exactly as they were at step 1.

```
docker compose stop
docker compose -p detourai start
```

Check out the commit before this change if you stay on the old names: the code's defaults now point at
`akrid_detourai`.

## When you are satisfied

The old containers and volumes take disk space and nothing else. Removing them is permanent:

```
docker compose -p detourai down
docker volume rm detourai_dbdata detourai_rpdata
```
