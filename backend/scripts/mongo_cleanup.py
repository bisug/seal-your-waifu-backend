import sys

sys.path.insert(0, ".")


async def main() -> None:
    from backend.database import seal_db

    await seal_db.ping()
    db = seal_db.db
    report: list[str] = []

    users = db["user_collectionsss"]
    res = await users.delete_many({"id": {"$exists": False}})
    report.append(f"users without id deleted: {res.deleted_count}")

    sessions = db["active_sessions"]
    # Global statistics (e.g. nguess_global_stats, gamebot_global_stats) intentionally do not have TTL
    res = await sessions.delete_many(
        {
            "expires_at_dt": {"$exists": False},
            "id": {"$nin": ["nguess_global_stats", "gamebot_global_stats"]},
        }
    )
    report.append(f"ephemeral sessions without expires_at_dt deleted: {res.deleted_count}")

    names = await db.list_collection_names()
    for cname in ("user_characters", "scraped_characters", "nguess_enabled_groups"):
        if cname in names:
            await db[cname].drop()
            report.append(f"dropped collection: {cname}")
        else:
            report.append(f"already absent: {cname}")

    for line in report:
        print(line)

    assert await users.count_documents({"id": {"$exists": False}}) == 0
    assert (
        await sessions.count_documents(
            {
                "expires_at_dt": {"$exists": False},
                "id": {"$nin": ["nguess_global_stats", "gamebot_global_stats"]},
            }
        )
        == 0
    )
    names_after = await db.list_collection_names()
    assert not {"user_characters", "scraped_characters", "nguess_enabled_groups"} & set(names_after)
    print("POST-CONDITIONS OK")


if __name__ == "__main__":
    from backend.core.event_loop import run_with_uvloop

    run_with_uvloop(main())
