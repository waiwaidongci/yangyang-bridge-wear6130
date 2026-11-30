from psycopg.types.json import Jsonb


SUMMARY = ("id, dataset_id, incumbent_run_id, candidate_run_id, survey_date, quota, seed, "
           "frame_size, strata, state, created_at, assessed_at")


def create(conn, batch_id, data, dataset_id, seed, frame_size, strata, actor, key):
    created = conn.execute(
        f"""INSERT INTO resurvey_batches(id,dataset_id,incumbent_run_id,candidate_run_id,survey_date,quota,seed,
            frame_size,strata,created_by,request_key)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(created_by,request_key) DO NOTHING RETURNING {SUMMARY}""",
        (batch_id, dataset_id, data.incumbent_run_id, data.candidate_run_id, data.survey_date, data.quota,
         seed, frame_size, Jsonb(strata), actor, key),
    ).fetchone()
    if created:
        return created, True
    existing = conn.execute(
        f"SELECT {SUMMARY} FROM resurvey_batches WHERE created_by=%s AND request_key=%s", (actor, key),
    ).fetchone()
    return existing, False


def insert_points(conn, batch_id, points):
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO resurvey_points(batch_id,point_id,stratum,selected,inclusion_probability,
               incumbent_prediction_mm,candidate_prediction_mm) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            [
                (batch_id, point["point_id"], point["stratum"], point["selected"], point["inclusion_probability"],
                 point["incumbent_prediction_mm"], point["candidate_prediction_mm"])
                for point in points
            ],
        )


def retrieve(conn, batch_id, lock=False):
    statement = "SELECT * FROM resurvey_batches WHERE id=%s FOR UPDATE" if lock else \
        "SELECT * FROM resurvey_batches WHERE id=%s"
    return conn.execute(statement, (batch_id,)).fetchone()


def latest(conn, limit, offset):
    return conn.execute(
        f"SELECT {SUMMARY} FROM resurvey_batches ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
        (limit, offset),
    ).fetchall()


def points(conn, batch_id, limit=None, offset=0):
    query = ("SELECT point_id, stratum, selected, inclusion_probability, incumbent_prediction_mm, "
             "candidate_prediction_mm, measured_wear_mm, received_at FROM resurvey_points "
             "WHERE batch_id=%s ORDER BY point_id")
    if limit is None:
        return conn.execute(query, (batch_id,)).fetchall()
    return conn.execute(query + " LIMIT %s OFFSET %s", (batch_id, limit, offset)).fetchall()


def record_measurement(conn, batch_id, point_id, measured):
    return conn.execute(
        """UPDATE resurvey_points SET measured_wear_mm=%s, received_at=now()
        WHERE batch_id=%s AND point_id=%s AND selected AND measured_wear_mm IS NULL RETURNING point_id""",
        (measured, batch_id, point_id),
    ).fetchone()


def pending_count(conn, batch_id):
    return conn.execute(
        "SELECT count(*) AS n FROM resurvey_points WHERE batch_id=%s AND selected AND measured_wear_mm IS NULL",
        (batch_id,),
    ).fetchone()["n"]


def complete(conn, batch_id, result):
    return conn.execute(
        """UPDATE resurvey_batches SET state='assessed', result=%s, assessed_at=now()
        WHERE id=%s AND state='open' RETURNING id""",
        (Jsonb(result), batch_id),
    ).fetchone()
