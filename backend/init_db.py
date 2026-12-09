"""Create the schema and load the seed data. Safe to run on every start."""
import db_client

db_client.init_db()
seeded = db_client.seed_if_empty()
print(("Seeded" if seeded else "Already seeded"), "database at", db_client.DB_PATH)
