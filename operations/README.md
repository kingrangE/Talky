# 운영 검증

## 초대 파일럿 7일 성과

기존 운영자 CLI의 `report` 명령은 지정한 기간에 처음 이용권을 받은 계정의 7일 성과를 JSON으로 출력한다. 아래 명령은 한국 시간 1월 1~11일 발급분을 1월 12일 0시 기준으로 집계하는 예시다.

```sh
python -m app.pilot_pass report --from 2026-01-01 --until 2026-01-12 --as-of 2026-01-12T00:00:00+09:00
```

`--until`은 제외하며 `--as-of`를 생략하면 실행 시각을 사용한다. 발급 경로는 운영자 초대(`operator`)와 테스트 결제(`test_payment`)로 구분한다. 결제 주문과 연결된 발급은 이후 환불되어도 테스트 결제에 남는다. 계정은 경로별 최초 발급 때 한 번 집계하며 이후 같은 경로의 재발급은 새 관찰 기간을 만들지 않는다. 두 경로를 모두 이용한 계정은 양쪽에 나타날 수 있어 행을 합산하면 중복될 수 있다.

`issued_accounts`는 발급 계정 수다. 모든 성과율의 분모는 발급 후 168시간이 지난 `mature_accounts`이며 나머지는 `still_observing_accounts`로 따로 표시한다. 분모가 0이면 비율은 `null`이다. 회수·환불된 계정도 168시간 후 분모에 포함하되, 행동은 최초 이용권의 발급 이후부터 만료·회수 직전까지만 인정한다.

| 지표 | 한 계정이 분자에 들어가는 조건 |
|---|---|
| `first_lesson_achieved` | 이용권으로 시작한 수업 한 회 이상을 성공적으로 완료했다. |
| `next_day_practiced` | 첫 달성 후 별도 회차를 시작하고, 첫 달성일보다 늦은 한국 날짜에 실제 답변을 제출했다. 재연습의 성공 여부는 묻지 않는다. |
| `transferred_chat_replied` | 달성한 수업에서 연결한 자유대화에 학습자 메시지가 실제 저장됐다. 시작 질문만 열어 본 계정은 제외한다. |

집계는 보존 중인 데이터에 한정된다. 대화나 계정을 삭제하면 과거 기준일로 다시 실행해도 해당 기록을 복원할 수 없다. 출력에는 계정별 행이나 원문이 없다. 합성 데이터로 기대값을 검증하려면 전용 테스트 DB를 지정하고 `python -m pytest -q tests/test_pilot_report.py`를 실행한다.

## 로컬 큐 부하 검증

2026-11-11에 전용 PostgreSQL 16 테스트 DB에서 8개 제출 스레드가 32개 대화에 각각 요청을 접수하고, 4개 처리 스레드가 추론 슬롯 2개를 공유하도록 검증했다. 모델 결과는 고정 문자열을 사용했다. 실제 LLM·STT·TTS, 네트워크 부하, Streamlit 연결 수를 측정한 결과가 아니다. 모델을 호출하지 않는 테스트이므로 초당 사용자 수나 GPU 용량 산정에 사용하면 안 된다.

32건이 모두 완료됐고 메시지는 정확히 64개, 모든 요청의 처리 시도는 1회였다. 전체 2.185초, 접수 p95 104.41ms, 대기 p95 1,865.22ms, 처리 p95 20.35ms였다. 대기 시간은 모든 접수 이후 처리 스레드를 시작하는 테스트 구조와 초기 모듈 로딩을 포함한다. 원본 수치는 `queue-load-result.json`에 보관했다.

```sh
TALKY_TEST_POSTGRES_DSN=postgresql+psycopg://USER:PASSWORD@HOST:PORT/talky_test \
TALKY_LOAD_RESULT=/tmp/talky-queue-load.json \
python -m pytest tests/test_operational_load.py -q -s
```

테스트는 이름이 `_test`로 끝나는 DB에서 임시 스키마를 생성하고 종료 시 제거한다. 운영 DB를 지정하지 않는다.

## 단계별 지연 조회

대화 생성, 종료 보고서, 시험 채점의 LangGraph 노드는 `talky.metrics` 로거로 JSON을 출력한다. `event=stage`는 단계, 소요 시간, 성공·오류를 기록한다. 작업자의 `event=job`은 요청 종류, 시도 횟수, 최초 접수 이후 대기 시간, 처리 시간을 기록한다. 재시도 시 대기 시간에는 이전 시도 시간이 포함된다. 입력 문장, 음성, 사용자 ID, 예외 원문은 이 운영 로그에 기록하지 않는다. Langfuse의 모델 입출력 수집 정책은 별도로 관리해야 한다.

CloudWatch Logs Insights에서 메시지 안 JSON을 추출해 볼 수 있다.

```text
fields @timestamp, @message
| parse @message /(?<payload>\{.*\})/
| fields jsonParse(payload) as m
| filter m.event = "stage"
| stats count(*) as calls, pct(m.duration_ms, 50) as p50_ms, pct(m.duration_ms, 95) as p95_ms by m.stage, m.outcome
```

운영 부하 검증은 실제 모델을 예열한 뒤 동시 사용자 수를 단계적으로 올려 접수 거절률, 큐 대기 p95, 단계별 p95, GPU VRAM·사용률, DB 연결 수를 함께 비교한다. 추론 슬롯을 늘렸을 때 p95와 실패율이 악화되면 이전 값으로 되돌린다. 이 저장소의 로컬 수치는 해당 운영 검증을 대신하지 않는다.
