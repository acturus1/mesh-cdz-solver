import json

with open('response.json', 'r', encoding='utf-8') as f:
    data = json.load(f)

print(f"{'Задание':<10} | {'Тип':<15} | {'UUID':<40} | {'Текст'}")
print("-" * 100)

for group in data['challenge_test_groups']:
    for task in group['challenge_tasks']:
        task_id = task['id']
        answer_type = task['answer']['type']
        
        if answer_type == 'answer/single':
            for opt in task['answer']['options']:
                text = opt.get('content', [{}])[0].get('content', opt.get('text', ''))
                print(f"{task_id:<10} | {answer_type:<15} | {opt['id']:<40} | {text}")
        
        elif answer_type == 'answer/multiple':
            for opt in task['answer']['options']:
                text = opt.get('content', [{}])[0].get('content', opt.get('text', ''))
                print(f"{task_id:<10} | {answer_type:<15} | {opt['id']:<40} | {text}")
        
        elif answer_type == 'answer/string':
            print(f"{task_id:<10} | {answer_type:<15} | {'(поле для ввода)':<40} |")
        
        print("-" * 100)
