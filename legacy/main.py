import os
import requests
import json
import uuid

print("=== ОТПРАВКА ОТВЕТОВ В ЦДЗ (Ручной multipart) ===")

# Ввод данных
# TOKEN = input("Вставь TOKEN (без 'Bearer '):\n").strip()
TOKEN = os.getenv("MESH_TOKEN", "").strip()
COOKIE_STR = input("\nВставь COOKIE_STR:\n").strip()
ATTEMPT_ID = int(input("\nВставь ATTEMPT_ID (challenge_attempt_id):\n").strip())

TASKS = [
    {
        "task_id": 802492424,
        "type": "single",
        "uuid": "bdec513d-d872-48b3-b310-2957357aa33f"  # 107
    },
    {
        "task_id": 802492427,
        "type": "single",
        "uuid": "94c89ac1-31bb-49cb-be7d-aad273923b6a"  # 116 (проверь!)
    },
    # Добавь сюда 2-е и 7-е задание, если знаешь ответы
]

URL = "https://uchebnik.mos.ru/webtests/exam/rest/secure/challenge/task/answer"

headers = {
    "Authorization": f"Bearer {TOKEN}",
    "User-Id": "15171042",
    "Profile-Id": "99999999",
    "Profile": '{"id":"99999999","type":"student"}',
    "X-Mes-Subsystem": "testw",
    "Accept": "application/json;charset=UTF-8",
    "Cookie": COOKIE_STR,
    "Origin": "https://uchebnik.mos.ru",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:160.0) Gecko/20100101 Firefox/160.0"
}

print("\nОтправляем...")
for t in TASKS:
    if t["type"] == "single":
        answer_data = {"@answer_type": "answer/single", "id": t["uuid"]}
    else:
        answer_data = {"@answer_type": "answer/multiple", "ids": [t["uuid"]]}

    payload = {
        "challenge_task_id": t["task_id"],
        "challenge_attempt_id": ATTEMPT_ID,
        "answer": answer_data
    }

    # Генерируем уникальный boundary, как это делает браузер
    boundary = "----geckoformboundary" + uuid.uuid4().hex
    
    # Собираем тело вручную
    body = f"--{boundary}\r\n"
    body += 'Content-Disposition: form-data; name="request"\r\n'
    body += 'Content-Type: application/json\r\n\r\n'
    body += json.dumps(payload, separators=(',', ':')) + "\r\n"
    body += f"--{boundary}--\r\n"

    # Устанавливаем правильный Content-Type с нашим boundary
    headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"

    try:
        # Отправляем как байты (data), а не как files
        response = requests.post(URL, headers=headers, data=body.encode('utf-8'))
        print(f"Задание {t['task_id']}: {response.status_code} - {response.text}")
    except Exception as e:
        print(f"Ошибка: {e}")
