"""Account-owned destinations for general questions and evidence-based reviews."""

PURPOSE = {"direct": ("other", "其他"), "summary": ("review", "工作回顾")}


def destination(store, db, account, action):
    purpose, title = PURPOSE[action]
    row = db.execute("SELECT conversation_id FROM special_sessions WHERE account=? AND purpose=?",
                     (account, purpose)).fetchone()
    if row:
        return row[0]
    child = store.new_conv(db, account, title, store.main(db, account))
    db.execute("INSERT INTO special_sessions VALUES(?,?,?)", (account, purpose, child["id"]))
    return child["id"]


def initialize(store, db):
    db.execute("""CREATE TABLE IF NOT EXISTS special_sessions(
        account TEXT NOT NULL, purpose TEXT NOT NULL CHECK(purpose IN ('other','review')),
        conversation_id TEXT NOT NULL, PRIMARY KEY(account,purpose), UNIQUE(account,conversation_id),
        FOREIGN KEY(account,conversation_id) REFERENCES conversations(account,id))""")
    # Rehome unclaimed legacy work without allocating a second attempt or changing its FIFO position.
    # A previously running Hermes turn retains the binding needed to recover its original receipt.
    queued = list(db.execute("""SELECT d.*,r.entry_id,r.created_at FROM dispatches d
        JOIN attempts a ON (a.account,a.id)=(d.account,d.submission_id)
        JOIN requests r ON (r.account,r.id)=(d.account,d.request_id)
        JOIN conversations c ON (c.account,c.id)=(d.account,d.target_id)
        WHERE d.status='queued' AND a.status='queued' AND c.kind='main' AND d.action IN ('direct','summary')"""))
    for row in queued:
        account, did, rid = row["account"], row["id"], row["request_id"]
        cid = destination(store, db, account, row["action"])
        db.execute("UPDATE dispatches SET target_id=? WHERE account=? AND id=?", (cid,account,did))
        db.execute("UPDATE attempts SET target_id=? WHERE account=? AND id=?", (cid,account,row["submission_id"]))
        db.execute("UPDATE records SET evidence=0 WHERE account=? AND dispatch_id=?", (account,did))
        store.record(db,account,cid,rid,did,"user",row["text"],row["created_at"],evidence=row["action"]!="summary")
        store.record(db,account,cid,rid,did,"dispatch",row["text"],row["created_at"])
        store.event(db,account,"queued",rid,cid,did)
