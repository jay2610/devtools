"""Create the tables, bucket, memory and owner that Strandly's AWS deployment would. Safe to repeat."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Attr

from strandly.core.constants import MEMORY_EVENT_EXPIRY_DAYS
from strandly.ops.ledger import STATUS_FAILED, STATUS_RUNNING
from strandly.ops.people import Person, person_to_item

# name setting: (hash key, range key, {index: (hash, range)}, expiry attribute); as in infra/stacks.
TABLES = {
    "STRANDLY_RUN_LEDGER_TABLE": ("task_id", None, {"recent": ("gsi_pk", "started_at")}, None),
    "STRANDLY_WORK_PRODUCT_TABLE": (
        "work_product_id",
        None,
        {"by_status": ("status", "updated_at"), "by_session": ("session_id", "created_at")},
        None,
    ),
    "STRANDLY_PEOPLE_TABLE": (
        "person_id",
        None,
        {
            "by_github": ("github_login", None),
            "by_slack": ("slack_user_id", None),
            "by_cognito": ("cognito_sub", None),
        },
        None,
    ),
    "STRANDLY_SCHEDULES_TABLE": ("id", "sk", {}, None),
    "STRANDLY_DEDUP_TABLE": ("thread_id", None, {}, "ttl"),
    "STRANDLY_MENTION_LOG_TABLE": ("mention_id", None, {"recent": ("gsi_pk", "seen_at")}, None),
}


def _keys(hash_key: str, range_key: str | None) -> list[dict[str, str]]:
    keys = [{"AttributeName": hash_key, "KeyType": "HASH"}]
    return keys + ([{"AttributeName": range_key, "KeyType": "RANGE"}] if range_key else [])


def _tables() -> None:
    db = boto3.client("dynamodb")
    existing = {
        name for page in db.get_paginator("list_tables").paginate() for name in page["TableNames"]
    }
    for setting, (hash_key, range_key, indexes, ttl) in TABLES.items():
        name = os.environ[setting]
        if name in existing:
            continue
        pairs = [(hash_key, range_key), *indexes.values()]
        attributes = sorted({key for pair in pairs for key in pair if key})
        extra = (
            {
                "GlobalSecondaryIndexes": [
                    {
                        "IndexName": index,
                        "KeySchema": _keys(*pair),
                        "Projection": {"ProjectionType": "ALL"},
                    }
                    for index, pair in indexes.items()
                ]
            }
            if indexes
            else {}
        )
        db.create_table(
            TableName=name,
            KeySchema=_keys(hash_key, range_key),
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in attributes],
            **extra,
        )
        if ttl:
            db.update_time_to_live(
                TableName=name, TimeToLiveSpecification={"Enabled": True, "AttributeName": ttl}
            )


def _owner() -> None:
    person = Person(
        person_id="owner",
        name=os.environ.get("OWNER_NAME") or "Owner",
        role="owner",
        github_login=os.environ.get("OWNER_GITHUB") or "",
        cognito_sub=os.environ["LOCAL_OWNER_SUB"],
    )
    boto3.client("dynamodb").put_item(
        TableName=os.environ["STRANDLY_PEOPLE_TABLE"], Item=person_to_item(person)
    )


def _close_interrupted_runs() -> None:
    """Nothing runs yet at startup, so a run still marked running was cut off by a crash or power loss."""
    table = boto3.resource("dynamodb").Table(os.environ["STRANDLY_RUN_LEDGER_TABLE"])
    page: dict = {}
    while True:
        page = table.scan(
            FilterExpression=Attr("status").eq(STATUS_RUNNING),
            **({"ExclusiveStartKey": page["LastEvaluatedKey"]} if page else {}),
        )
        for row in page["Items"]:
            table.update_item(
                Key={"task_id": row["task_id"]},
                UpdateExpression="SET #s = :s, #e = :e, ended_at = :t",
                ExpressionAttributeNames={"#s": "status", "#e": "error"},
                ExpressionAttributeValues={
                    ":s": STATUS_FAILED,
                    ":e": "Strandly stopped before this run finished.",
                    ":t": datetime.now(timezone.utc).isoformat(),
                },
            )
        if "LastEvaluatedKey" not in page:
            return


def main() -> None:
    _tables()
    _close_interrupted_runs()
    s3 = boto3.client("s3")
    bucket = os.environ["STRANDLY_SESSION_BUCKET"]
    if bucket not in {b["Name"] for b in s3.list_buckets()["Buckets"]}:
        s3.create_bucket(
            Bucket=bucket,
            CreateBucketConfiguration={"LocationConstraint": os.environ["AWS_REGION"]},
        )
    schedules = boto3.client("scheduler")
    group = os.environ["STRANDLY_SCHEDULES_GROUP"]
    if group not in {g["Name"] for g in schedules.list_schedule_groups()["ScheduleGroups"]}:
        schedules.create_schedule_group(Name=group)
    control = boto3.client("bedrock-agentcore-control")
    memories = control.list_memories()["memories"]
    memory = (
        memories[0]["id"]
        if memories
        else control.create_memory(name="strandly", eventExpiryDuration=MEMORY_EVENT_EXPIRY_DAYS)[
            "memory"
        ]["id"]
    )
    _owner()
    Path(os.environ["LOCAL_STATE"], "memory-id").write_text(memory)


if __name__ == "__main__":
    main()
