import os
import requests
import json
from dotenv import load_dotenv
from datetime import datetime

load_dotenv()

TOKEN = os.getenv('MESH_TOKEN')
PROFILE_ID = os.getenv('PROFILE_ID')
PERSON_ID = os.getenv('PERSON_ID')

# Проверка
if not TOKEN or not PROFILE_ID or not PERSON_ID:
    print("Ошибка: проверь .env")
    exit(1)

headers = {
    'Accept': 'application/json, text/plain, */*',
    'Authorization': f'Bearer {TOKEN}',
    'Profile-Id': PROFILE_ID,
    'Profile-Type': 'student',
    'X-Mes-Role': 'student',           # <--- ВОТ ЭТО РАБОТАЕТ
    'X-mes-subsystem': 'familyweb',
    'Referer': 'https://school.mos.ru/diary/schedules/day',
    'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64; rv:160.0) Gecko/20100101 Firefox/160.0',
}

# Можно поменять дату
today = datetime.now().strftime('%Y-%m-%d')

params = {
    'person_ids': PERSON_ID,
    'begin_date': today,
    'end_date': today,
    'expand': 'marks,homework',
    'source_types': 'PLAN'
}

print(f"📅 Домашние задания на {today}\n")

resp = requests.get(
    'https://school.mos.ru/api/eventcalendar/v1/api/events',
    headers=headers,
    params=params
)

if resp.status_code != 200:
    print(f"❌ Ошибка {resp.status_code}: {resp.text}")
    exit(1)

data = resp.json()
lessons = data.get('response', [])
print(lessons)

if not lessons:
    print("На сегодня домашек нет.")
    exit(0)

for lesson in lessons:
    subject = lesson.get('subject_name') or 'Без названия'
    start = lesson.get('start_at', '')[:16].replace('T', ' ')
    
    hw = lesson.get('homework')
    if hw and hw.get('descriptions'):
        print(f"⏰ {start} | {subject}")
        for desc in hw['descriptions']:
            print(f"   📝 {desc}")
        
        materials = hw.get('materials', {})
        if materials.get('count_homework', 0) > 0:
            print(f"   🔗 ЦДЗ: {materials['count_homework']} шт.")
        print()

print("✅ Готово!")
