# Q11에서 수업과 자유대화로 이어지는 경로 검증

## 선택 번역 오류와 모바일 첫 방문 · 2026-11-30

기준 커밋 `d2ee702`의 코드와 프런트엔드 빌드를 격리해 Chrome 152.0.7977.65, 로컬 Ollama 0.20.5의 `ax4-light:latest`(40316cf0eb00), 전용 PostgreSQL 16.4의 임시 계정으로 확인했다. 같은 소풍 질문에서 기존 번역 API는 HTTP 503을 반환했고 모델은 HTTP 500으로 종료됐다. 출력 JSON 스키마의 12,000자 최대 길이를 제거하자 같은 모델 요청은 성공했다. 서버는 계속 빈 값과 12,000자 초과 응답을 거부한다.

첫 성공 응답에서 모델은 질문을 번역하다가 공원을 추천하는 답을 덧붙였다. 질문형을 유지하는 번역 예와 한국어 지시를 추가한 뒤 Chrome에서 ‘한국어로 확인하기’를 눌렀을 때 API는 200을 반환했다. 실제 출력은 “이웃들이 소풍을 계획하고 있습니다. 우리에게 공원이나 해변 중 어느 쪽을 선택하겠고, 그 이유는 무엇인가요?”였다. 새로고침 후에도 같은 번역을 읽었다. 같은 모델에서 “What did you like most?”의 질문형과 “I did not go to the beach. Did Mina go?”의 부정·이름·후속 질문도 보존했다. 소유자 제한, 캐시, 재시도, 동시 호출, 서버 길이 검사를 포함한 `tests/test_reply_translation.py` 9건이 통과했다. 기존 캐시를 일괄 재생성하지 않았다.

비로그인 새 모바일 Chrome 세션에서 홈페이지의 ‘통합 말하기 연습 둘러보기’를 따라갔다. 기준 커밋의 무료 체험은 11문항 모의고사·의견 수업·자유대화와 로그인 필요 여부를 설명한다. 파일럿은 ‘7일 파일럿 이용권’과 잔여 회차 확인·이어하기를 안내하지만, 첫 방문자는 몇 회를 제공하는지 또는 무료 수업과 어떤 학습 경험이 다른지 알 수 없었다.

| 모바일 뷰포트 | 홈페이지의 통합 연습 링크 상단 | 통합 연습의 무료 / 파일럿 카드 상단 | 작업 중 복습 안내를 반영한 첫 방문 화면 |
| --- | --- | --- | --- |
| 390×844 | 770px | 206 / 665px | ‘세 번의 의견 수업’과 ‘이전 회차와 나란히 복습’이 728px부터 보이고 파일럿 확인 버튼은 863px에서 시작한다. |
| 360×740 | 770px | 206 / 744px | 파일럿 카드와 혜택 문구(807px)가 첫 화면 아래에 있다. 홈페이지의 통합 연습 링크도 스크롤해야 보인다. |

두 크기에서 기준 커밋의 수평 넘침은 없었다. 복습 담당자의 진행 중 화면은 무료와 파일럿의 차이를 설명하며, 작은 화면에서는 해당 설명까지 스크롤해야 한다. 이 점검은 화면 구성과 가시 위치를 측정한 것으로 실제 방문자의 이해도 조사나 구매 완료 검증은 포함하지 않았다.

## 파일럿 이용권과 실제 Chrome·Ollama 통합 검증 · 2026-11-30

빈 전용 DB `pilot_chrome_test`에 전체 마이그레이션을 실행해 `0026_pilot_pass`까지 적용했다. PostgreSQL 16.4와 pgcrypto 1.3을 사용했다. `feature/speaking-transfer`의 `54acc68` 기반 미커밋 작업본을 다시 빌드한 뒤, 390×844 Chrome 152.0.7977.65에서 검증했다. 실행마다 새 QA 계정을 등록하고 실제 CLI로 7일·3회 이용권을 발급했다. 브라우저 요청은 모두 실제 API가 처리했고 일반 워커가 로컬 Ollama `ax4-light:latest`(40316cf0eb00)로 두 답변을 평가했다.

| 확인 지점 | 화면·상태 API·CLI 잔여 횟수 | 해당 계정 DB의 수업 수 / 완료 수 / 연결 대화 수 |
| --- | --- | --- |
| `/?practice=1` 진입 후 로그인 | 3 / 3 / 3 | 0 / 0 / 0 |
| 첫 답 “I would plant vegetables.”가 재시도 판정을 받은 후 이용권으로 복귀 | 3 / 3 / 3 | 1 / 0 / 0 |
| 같은 수업 ID로 재개해 “Vegetables. We can share the harvest with our neighbors.”로 달성한 직후, 같은 로그인 세션의 새 탭에서 확인 | 2 / 2 / 2 | 1 / 1 / 0 |
| 자유대화 진입 후 이용권 재조회 | 2 / 2 / 2 | 1 / 1 / 1 |

자유대화에서 소풍 장소와 이유를 묻는 영어 첫 질문이 화면에 바로 표시됐고, 대화 API에 `opinion-transfer` 시작 턴 한 개가 있었다. 초기 QA 스크립트는 이미 열린 자막을 눌러 닫았고 별도 탭 확인에는 단일 페이지 컨텍스트를 사용했다. 자막의 실제 가시성을 기다리고 명시적인 동일 로그인 컨텍스트로 두 탭을 열도록 수정한 뒤 전체 경로가 통과했다. 환경에서는 Piper 미설치와 선택적 한국어 번역의 모델 오류가 로그에 남았다. 영어 자막·수업 완료·회차 차감·자유대화 연결은 정상 동작했다. 마이크와 음성 출력은 검증 범위에서 제외했다.

재실행 시 pgcrypto가 있는 로컬 PostgreSQL(54251)에 위 이름의 전용 DB를 준비하고 다음 환경을 API·워커 터미널에 적용한다. 워커는 `app.mock_exam.worker`를 그대로 실행한다. CLI 발급, UI 로그인, 실제 모델 재시도·달성, 독립적인 SQL 대조는 [브라우저 검사](pilot.cjs)가 실행한다.

```sh
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=54251 POSTGRES_USER=qa POSTGRES_DB=pilot_chrome_test
export LANGFUSE_ENABLED=false LANGSMITH_TRACING=false LLM_PROVIDER=ollama MODEL_NAME=ax4-light:latest
npm --prefix frontend run build
.cache/transfer-qa/venv/bin/python -m alembic upgrade head
# 별도 터미널에서 각각 실행
.cache/transfer-qa/venv/bin/python -m uvicorn app.api:app --host 127.0.0.1 --port 54262 --no-access-log
.cache/transfer-qa/venv/bin/python -m app.mock_exam.worker
node operations/experiments/speaking-transfer-qa/pilot.cjs
```

## 의견과 이유 판정 수정 후 대조 · 2026-11-30

같은 로컬 Ollama 모델 `ax4-light:latest`(40316cf0eb00), 온도 0에서 기존 평가기 기록과 수정 후 결과를 비교했다. 채점 모델은 선택과 이유를 분류하고 각각 답변에서 인용한다. 서버는 꽃 또는 채소 선택과 관련 있는 이유가 서로 겹치지 않는 원문으로 확인될 때만 수업을 완료한다. 한국어 안내와 재시도용 영어 예문은 검토된 수업 문구를 사용한다.

| 같은 답변 | 수정 전 평가기 | 수정 후 |
| --- | --- | --- |
| I would plant vegetables. | `response_invalid` | 재시도, 선택의 장점을 하나 덧붙이도록 안내 |
| Vegetables. We can share the harvest with our neighbors. | `response_invalid` | 달성, 근거 “We can share the harvest with our neighbors” |
| My bus is late because it is raining. | `response_invalid` | 재시도 |
| Flowers because 정원이 예뻐요. | 재시도, 일반 목표 안내 | 재시도, 선택과 이유를 모두 영어로 말하도록 안내 |
| I would plant vegetables because we can use them for soup. | 달성, 영어 예문란에 한국어 | 달성, 한국어 성공 안내와 빈 예문란 |
| Flowers because I choose flowers. | `response_invalid` | 재시도 |
| Flowers because the bus was late. | `response_invalid` | 재시도 |
| Flowers or vegetables? I have no idea. | `response_invalid` | 재시도 |

복구된 중간 버전은 “I would plant trees. They give us shade.”도 달성 처리했다. 선택의 범주를 별도로 판정한 뒤에는 이 답을 재시도로 돌리고, “Roses would smell lovely.”는 꽃을 고른 이유가 있는 답으로 받아들였다. 선택 반복, 무관한 별도 문장, 양쪽 모두 좋다는 답, 끝나지 않은 because 절, 스페인어 이유, 선택 없는 이유까지 포함해 [검증 입력 16개](opinion_contrast.py)를 구성했다. 수정 후 16건 모두 기대 판정과 언어 계약을 통과했다(달성 3건, 재시도 13건). PostgreSQL 16.2와 pgcrypto를 사용한 수업 회귀 검사 `tests/test_learning*.py`도 105건 모두 통과했다.

같은 수업에 실제 FastAPI와 학습 워커를 통해 위 표의 첫 두 답을 차례로 제출했다. PostgreSQL 재조회에서 첫 답은 `evaluated/retry`와 미완료였고 “고른 식물을 심으면 어떤 점이 좋을지 이유를 하나 덧붙여 보세요.”와 “Flowers would bring bees to the garden.”가 반환됐다. 두 번째 답에서 `evaluated/achieved`와 독립 완료가 저장됐다. 16개 입력의 대조는 평가 함수에서 실행했고, 한영 혼용 입력은 제품의 한글 검사에서 처리한다. 이 실험은 텍스트 제출 경로와 해당 모델의 소수 표본을 다룬다.

로컬 QA 환경에서 다음 명령으로 모델 판정, 근거 인용, 안내 및 예문란을 재검사할 수 있다.

```sh
export PYTHONPATH=. LANGFUSE_ENABLED=false LLM_PROVIDER=ollama MODEL_NAME=ax4-light:latest
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=54121 POSTGRES_USER=qa POSTGRES_DB=transfer_flow_test
.cache/transfer-qa/venv/bin/python operations/experiments/speaking-transfer-qa/opinion_contrast.py
```

## 실제 Ollama 의견 평가 재검증 · 2026-11-30

M2 Pro, Ollama 0.20.5, `ax4-light:latest`(40316cf0eb00)에서 일반 채팅은 HTTP 200이었고 기존 수업 평가기는 같은 모델에서 HTTP 500을 재현했다. Ollama 로그에는 `number of repetitions exceeds sane defaults`, 문법 초기화 실패, 모델 실행 프로세스 종료와 EOF가 차례로 남았다. 근거 인용 필드의 `maxLength: 4000`을 생성용 JSON 스키마에서 제외한 뒤 동일 모델과 입력에서 HTTP 200을 확인했다. 서버에서는 계속 4,001자 근거를 거부한다.

전용 PostgreSQL의 일회성 스키마에서 FastAPI 수업 시작·텍스트 제출, 실제 학습 워커와 로컬 모델 호출, 저장 결과 재조회를 실행했다. 모델 응답 대체 없이 얻은 결과다.

| 입력 | API에서 재조회한 결과 |
| --- | --- |
| I would plant vegetables because we can use them for soup. | `evaluated`, `achieved`, `give_opinion_reason`, `independent`. 수업이 완료됐다. 영어 제안란에는 한국어 문구가 들어갔다. |
| I would plant vegetables. | `failed`, `response_invalid`. 수업은 완료되지 않았다. 모델이 이유 없는 선택을 성공으로 판정하고 영어 안내를 생성해 서버 검증에서 거절됐다. 학습자에게 필요한 이유 추가 안내는 전달되지 않았다. |

이 두 사례는 로컬 모델의 추론과 저장 경로를 검증한다. 의미 판정 정확도나 코칭 품질을 일반화할 수 없으며, 아래 브라우저의 성공 화면은 기존에 모델 응답을 고정하고 실행한 별도 검사다.

## 최종 브라우저 통합 결과 · 2026-11-30

워크트리 변경분으로 운영 프런트엔드를 재빌드했다. FastAPI 54125, 전용 PostgreSQL 16.2의 `transfer_flow_test`에서 실제 Alembic 0024→0025 업그레이드를 실행하고 버전 테이블에서 `0025_learning_transfer`를 확인했다. 이전 스키마는 모델로 초기화한 QA DB다.

Chrome 390×844에서 익명 시험 복구 링크를 열어 Q11 결과의 수업 시작을 누르고 로그인했다. 새 정원 상황에서 텍스트로 채소를 선택한 이유를 제출했고, 수업 완료 후 자유대화에서 새 소풍 장소를 묻는 첫 질문의 자막을 펼쳤다. 그 질문에 공원을 선택한 이유를 제출해 HTTP 200과 대기 접수를 받고, 실제 턴 조회 API에서 같은 답변을 다시 읽었다. 브라우저 예외는 0건이었다.

| 실제로 실행한 부분 | 합성 입력과 검증 한계 |
| --- | --- |
| 복구 토큰 검증·쿠키 발급, 시험 결과 조회, 로그인, 수업 시작·텍스트 접수·평가 결과 검증·완료 저장, 대화 생성, 워커의 첫 질문 저장, 첫 답 접수 및 재조회 | 시험을 응시하고 채점하는 단계는 건너뛰었다. 전용 DB에 합성 문항과 완료 보고서를 넣었다. 제품 시험 원문이나 사용자 자료는 사용하지 않았다. |
| 수업 평가가 실패할 때와 성공할 때의 화면 | 실제 Ollama A.X 평가 요청은 HTTP 500으로 실패했고 6회 시도 후 `processing_failed`가 됐다. 성공 경로는 지정한 합성 답변에 한해 구조화 모델 출력을 고정했다. 의미 판정 품질은 미검증이다. |
| 자유대화 생성 POST와 첫 질문 PUT의 응답 유실 | Chrome에서 실제 서버 응답 2xx를 받은 직후 첫 응답을 각각 폐기했다. 오류 안내 뒤 재시도한 결과 POST 3회에서 대화 ID 1개, 첫 질문 PUT 2회에서 접수 ID 1개였다. 이후 첫 답변 제출까지 진행됐다. |
| 합성 데이터 분리 | 수업 전환 이후 URL·Referer·본문에서 합성 시험 내용과 복구 토큰이 발견된 사례는 0건이었다. DB의 수업 정의, 수업 턴, 대화 메시지, 대화 턴에서도 합성 시험 내용 표식은 0건이었다. 아래의 인증정보 전달은 별도로 관찰했다. |

**수정할 사항.** 텍스트 답변 평가가 실패한 수업을 실제 Chrome에서 다시 열자 상태 영역에 “녹음을 처리하지 못했어요. 다시 녹음해 주세요.”가 표시됐다. 답변 입력 방식에 맞는 재시도 안내가 필요하다. 복구 링크로 처음 진입할 때 같은 출처의 `/api/auth/me` 요청 Referer에 복구 토큰이 들어갔고, 수업 전환 이후 API 요청에서도 기본 경로 `/`인 `talky_exam` 쿠키가 전송됐다. 시험 외 API로 복구 인증정보가 전달되지 않게 하려면 초기 referrer 정책과 쿠키 경로를 함께 검토해야 한다. 이번 검사에서 외부 도메인 노출은 관찰하지 않았다.

**복구 인증정보 재검증 (2026-11-30).** 수정 후 로컬 Chrome에서 합성 복구 링크 진입 9건과 기존 루트 쿠키로 진입 8건의 후속 요청을 확인했다. Referer에서 복구 토큰이 관찰된 요청과 시험 API 밖으로 시험 쿠키가 전송된 요청은 모두 0건이었다. 두 경우 모두 계정 로그아웃 뒤 시험 결과를 다시 조회할 수 있었다. 기존 쿠키는 앱 문서를 다시 불러올 때 시험 경로의 세션 쿠키로 전환된다.

**재실행.** 이 워크트리의 전용 QA DB를 사용한다. 아래 환경으로 각각 새 터미널에서 API와 워커를 실행한 뒤 세 번째 터미널에서 Chrome 검사를 실행한다. 워커는 수업의 평가 모델 출력만 대체한다. 첫 답변 접수 이후의 모델 회신, 마이크 및 실제 음성 합성은 이 검사의 통과 조건에 포함되지 않는다.

```sh
export POSTGRES_HOST=127.0.0.1 POSTGRES_PORT=54121 POSTGRES_USER=qa POSTGRES_DB=transfer_flow_test
export PYTHONPATH=. MOCK_EXAM_SET_DIR=.cache/transfer-qa/sets LANGFUSE_ENABLED=false MODEL_NAME=ax4-light:latest
# API
.cache/transfer-qa/venv/bin/python -m uvicorn app.api:app --host 127.0.0.1 --port 54125 --no-access-log
# 워커
.cache/transfer-qa/venv/bin/python operations/experiments/speaking-transfer-qa/fixture_worker.py
# Chrome
node operations/experiments/speaking-transfer-qa/flow.cjs
```

2026-11-30에 `feature/speaking-transfer`의 기준 커밋 `54acc68`에서 시작했다. 아래 초기 결과와 구현 후 판정할 항목을 구분한다.

## 초기 실행 결과

| 실행 | 관찰 |
| --- | --- |
| macOS 26.3.1 arm64, Node 23.10.0, npm 10.9.2 | 프런트엔드 설치와 Vite 8.3.8 운영 빌드 성공. 기존 화면 테스트 50/50 통과. 저장소 권장 Node는 24다. |
| Vite와 Chrome 152.0.7977.65 | 127.0.0.1:54119에서 UI 200. 390×844 화면에서 합성 Q11 결과의 키보드 포커스·Enter 펼침과 결과 조회 503의 접근 가능한 경고를 확인했다. 두 화면 모두 수평 넘침이 없었고 axe 4.14.1의 WCAG 2.0/2.1 A·AA 자동 검사 결과는 0건이었다. |
| Python 3.11.13, PostgreSQL 16.2 | 로컬 전용 DB 54121, FastAPI 54120에서 스키마 상태 200 및 비인증 계정 조회 401. 개발 Vite의 기본 API 프록시는 8501이므로 실제 API와 빌드 화면을 함께 보려면 http://127.0.0.1:54120/ 를 사용한다. |
| 학습·대화 시작·시험 개인정보 백엔드 테스트 | 전용 DB에서 아래 세 파일 68/68 통과. 음성 모델을 대체하는 기존 테스트를 포함한다. 실제 음성 품질은 이 수치에 포함되지 않는다. |
| 구현 중 추가된 대화 시작 API | 임시 계정 가입 201, 로그인 200, 새 대화에서 `opinion-transfer` 시작 요청 200. 같은 요청 ID로 재전송했을 때 같은 대기 접수 ID를 반환했다. |

Docker 데몬이 꺼져 있었고 macOS arm64용 고정 버전 Piper 음성 패키지를 설치할 수 없어 QA 가상환경에서 Piper만 제외했다. 임베디드 PostgreSQL에는 pgcrypto 확장이 없어 Alembic 첫 마이그레이션이 중단됐다. 이 DB는 테스트 픽스처와 같은 SQLAlchemy 모델로 초기화했다. 운영 마이그레이션, 실음성 합성, 실제 음성 모델과 전체 화면 전환은 후속 판정 대상이다.

## Q11 선택과 반례

`app/mock_exam/content.py`의 문항 배치는 Q11을 의견 표현(준비 45초, 응답 60초), Q5를 질문 응답(3초, 15초)으로 정의한다. 의견과 이유를 묶어 말한 뒤 새 상황에서 다시 해 보는 목표를 Q11로 설명할 수 있다. Q5에 짧게 정확히 답하고도 이유를 말하지 않은 경우, 그 자체로 의견 수업을 권할 근거가 부족하다. 반대로 Q11에서 이미 의견과 이유를 충분히 말한 학습자가 Q5의 짧은 즉답에 어려움을 겪는다면 Q5 연습이 더 직접적이다. Q11 미응답이나 부분 보고서의 근거 부족도 개인의 약점으로 단정할 수 없다. 따라서 Q11은 이번 수업의 진입점이며, 최저점이나 개인별 최우선 과제라는 주장은 별도의 근거가 필요하다.

## 구현 후 수용 기준

| 사례 | 테스트 입력과 통과 조건 |
| --- | --- |
| 결과에서 수업 시작 | 로그인 계정의 합성 결과에 Q5와 Q11을 함께 넣는다. Q11에서 목표를 알아보고 한 번의 선택으로 `opinion-reason` 수업을 연다. Q5를 펼치거나 낮은 점수를 넣어도 Q11 경로로 오인하지 않는다. |
| 익명·부분 결과 | 익명 결과에서 기존 시험 결과를 읽을 수 있다. 계정이 필요한 동작은 로그인 필요성을 안내한다. Q11 점수 없음, Q11 항목 자체 없음, 부분 보고서를 각각 시도해 근거 없는 약점 판정과 빈 화면을 확인한다. |
| 수업 평가 | 같은 선택을 말하되 첫 발화는 의견만, 두 번째는 관련 이유까지 포함한다. 첫 발화는 무엇을 보충할지 알려 주고, 두 번째는 목표 달성으로 진행한다. 다른 선택과 동의어도 의미가 맞으면 통과한다. 실마이크는 정상으로 가정한다. |
| 자유대화 전이 | 완료 화면에서 새 상황의 `opinion-transfer`를 시작한다. 첫 메시지는 AI가 보내며 선택과 이유를 묻는다. 사용자가 새 이유를 말하면 일반 자유대화 방식으로 후속 발화가 이어진다. 재시도·빠른 두 번 누르기·새로고침에서 대화와 첫 턴 중복을 센다. |
| 시험 자료 분리 | 합성 시험의 문제·전사·피드백·복구 토큰에 각각 다른 식별 문자열을 넣는다. 전환 이후 수업/대화 요청의 URL·헤더(Referer 포함)·본문, 저장된 메시지와 작업 입력에 해당 문자열이 0건인지 확인한다. 같은 출처 Referer가 복구 토큰을 전달하는 경우도 실패로 기록한다. 실제 시험 원문·녹음은 테스트 자료나 결과에 넣지 않는다. |
| 전송·평가 실패 | 시작 요청 503, 접수 후 응답 유실, 평가 지연, 대화 시작 실패를 개별 주입한다. 실패와 대기가 텍스트로 구분되고 재시도가 가능하며, 접수 유실 재시도는 같은 시도를 되찾아야 한다. 다른 계정에서 해당 수업이나 대화를 열면 내용이 노출되지 않아야 한다. |
| 접근성 | 데스크톱과 모바일에서 Tab·Shift+Tab·Enter/Space로 결과→수업→대화를 진행한다. 단계 전환 후 포커스가 문맥을 알려 주고, 오류 후 복구 버튼에 닿아야 한다. 보이는 포커스, 읽을 수 있는 버튼명, 상태·오류 알림, 자막, 200% 확대에서 조작 가능 여부를 검사한다. VoiceOver로 실제 안내와 포커스를 확인한다. |

## 재실행

저장소 루트에서 실행한다. 브라우저 도구는 제품 의존성에 추가하지 않고 워크트리의 무시된 캐시에 설치한다. 첫 명령의 서버는 별도 터미널에 둔다.

```sh
npm --prefix frontend run dev -- --port 54119 --strictPort
npm install --prefix .cache/transfer-qa/browser --no-save --no-package-lock playwright-core@1.65.1 axe-core@4.14.1
node operations/experiments/speaking-transfer-qa/browser.cjs
```

브라우저 검사는 실제 Chrome에 합성 결과와 503 응답을 주입한다. 접근성 규칙 위반이 있으면 규칙 이름과 대상 선택자를 출력하고 실패로 종료한다. 같은 워크트리의 전용 DB와 가상환경을 사용한 서버 회귀 명령은 다음과 같다.

```sh
TALKY_TEST_POSTGRES_DSN=postgresql+psycopg://qa@127.0.0.1:54121/talky_qa_test .cache/transfer-qa/venv/bin/python -m pytest -q tests/test_learning.py tests/test_conversation_starters.py tests/test_mock_exam_privacy.py
```

## 고정 전이 질문 표시 지연 (2026-11-30)

수업 완료 화면의 전이 버튼을 누른 시점부터 영어 질문이 보이기까지 측정했다. 기존 화면은 워커가 저장한 질문을 1.5초 주기로 조회한 뒤 자막을 접어 두었다. 비교에서는 기존 화면의 자막 버튼이 생기는 즉시 자동으로 눌렀다. 개선 화면은 서버가 접수한 고정 질문을 먼저 보여주고, 저장된 메시지가 도착하면 열린 자막으로 이어서 표시한다.

| Chrome 8계정 동시 실행 | 변경 전 | 변경 후 |
| --- | ---: | ---: |
| 질문 표시 p50 / p95 | 1,743 / 1,881 ms | 133 / 322 ms |
| 저장된 메시지가 화면에 반영된 시점 p95 | 1,881 ms | 1,851 ms |
| 자막을 열어야 했던 흐름 | 32/32 | 0/32 |

M2 Pro에서 실제 Chrome, FastAPI, 별도 임시 PostgreSQL 16.2를 사용했다. 조건별 4회에 걸쳐 매회 8개 계정이 동시에 시작했다. 실행 순서는 변경 전·후·후·전을 두 번 반복했다. 매회 계정마다 별도 대화에 텍스트 작업을 하나씩 넣어 두 워커가 전이 요청과 함께 처리하도록 했다. 추론 슬롯은 2개, 텍스트 모델 대체 지연은 200ms였고 브라우저의 1.5초 상태 조회 주기는 같았다. 화면은 10ms 간격으로 관측했고 두 조건 모두 32회 저장된 질문이 한 번만 나타나는지 확인했다. 실제 음성 합성, 번역, 외부 모델, 인터넷 왕복 지연은 측정하지 않았다.
