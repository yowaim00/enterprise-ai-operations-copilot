import json

from database import count_employees
from magnitude_client import SUPPORTED_DEPARTMENTS, ModelReplyError, request_reply


def read_department(reply: str) -> str | None:
    try:
        data = json.loads(reply)
    except json.JSONDecodeError:
        return None

    department = data.get("department") if isinstance(data, dict) else None
    if department in SUPPORTED_DEPARTMENTS:
        return department
    return None


def main() -> None:
    question = input("Apna question likho: ").strip()
    if not question:
        print("Please type a headcount question.")
        return

    try:
        reply = request_reply(question)
    except ModelReplyError:
        print("Model se reply nahi mila. Magnitude open hai aur model ready hai, ye check karo.")
        return

    department = read_department(reply)
    if department is None:
        print("Please choose Sales or Finance.")
        return

    count = count_employees(department)
    print(f"{department} headcount: {count}")


if __name__ == "__main__":
    main()
