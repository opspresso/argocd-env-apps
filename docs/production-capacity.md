# 서비스 용량과 DB 연결 예산

운영 클러스터는 EKS `eks-demo`(Auto Mode, phase `prod`)입니다. 노드는 두 종류입니다.

- core: on-demand NodePool `core-2c`의 Graviton arm64 노드 1대(`m7g.large`, `ap-northeast-2c`)입니다.
  terraform-env-demo `demo/6-eks-node/51-core.tf`가 `core_zones`의 AZ마다 1대를 만들고, eks-demo는 비용을 위해 한 AZ만 둡니다.
  taint `opspresso.com/tier=core`가 있어 toleration이 있는 Pod만 올라갑니다.
- Spot: 동적 NodePool `general`이 나머지 Pod와 추가 용량을 만듭니다. Forge·rovr Sandbox, Delivery build, GitHub runner는
  전용 NodePool(`workspaces`, `rovr-sandboxes`, `delivery-*`, `gha-runners`)을 씁니다.

실제 사용량은 배포 때 다시 확인합니다.

## EKS 워크로드

requests는 `eks-demo`에서 측정한 7일 working set p95(2026-11-10 기준)에 여유를 더한 값입니다. 아래 표는 Git 렌더 값이며
eks-demo의 live Deployment·StatefulSet·HPA와 같습니다(2026-12-04 확인). memory limit은 48 동시 요청 부하
시험 peak(Studio 1.1Gi, Memory 530Mi, Models 400Mi, Knowledge 230Mi, Forge 185Mi)보다 크게 둡니다.
Models의 400Mi는 v0.1.10의 요청 signal 누수 수정 전에 측정한 값입니다. 수정 후 같은 부하를 반복했을 때 working set은
54~79Mi에서 늘지 않았고 재시작은 없었습니다. Models limit 1Gi는 이 값보다 크므로 유지합니다.
CPU HPA를 쓰는 Studio·Memory는 70% 목표가 의미 있도록 CPU request를 50m로 유지합니다.

| 워크로드 | requests CPU / memory | memory limit | 확장 |
| --- | --- | --- | --- |
| Studio web | 50m / 384Mi | 2Gi | 2~6, active Agent 실행 8/Pod·app CPU 70% |
| Studio schedule ticker | 10m / 16Mi | 32Mi | 1 |
| Memory web | 50m / 256Mi | 1Gi | 2~6, app CPU 70% |
| Knowledge web | 25m / 224Mi | 1Gi | 2, app CPU 70% |
| Knowledge queue worker | 25m / 160Mi | 2Gi | 1, web과 분리 |
| Forge controller/gateway/worker | 20m / 256Mi | 1Gi | 2, app CPU 70% |
| Models | 10m / 160Mi | 1Gi | 2, app CPU 70% |
| Runway | 10m / 128Mi | 512Mi | 2 |
| Documents | 100m / 256Mi | 1Gi | 초기 배포값. 2~3, app CPU 70% |
| AgentOps console | 10m / 160Mi | 768Mi | 2 |
| AgentOps Identity | 10m / 160Mi | 512Mi | 고정 2, HPA 없음 |
| rovr | 10m / 64Mi | 512Mi | 고정 2, HPA 없음 |
| PostgreSQL | 40m / 832Mi (CPU limit 2) | 2Gi | 단일 StatefulSet, 550 connections |
| Runway pool PostgreSQL | 15m / 80Mi | 512Mi | 단일 StatefulSet |
| Forge Sandbox | 1 / 2Gi | 2Gi | namespace에서 최대 Pod32·Job32 |

Studio의 active execution metric은 Studio Agent 실행을 나타냅니다. native 모델 요청은
Forge가 별도 집계합니다. Istio sidecar CPU는 앱 CPU에 합산하지 않습니다.
노드 수 계산은 sidecar·DaemonSet·rolling surge와 가장 큰 노드 한 대 손실까지 포함해야 합니다.

core 노드는 1대이므로 이 노드의 손실이 가장 큰 단일 장애입니다. 플랫폼 PostgreSQL(`agent-studio/postgres-0`)과
Runway pool PostgreSQL(`delivery-pool/postgres-0`)은 core를 required affinity로 요구합니다. 노드를 잃으면 static NodePool이
새 노드를 만들 때까지 두 DB가 멈추고, DB를 쓰는 모든 Agent 서비스 요청과 Runway 리소스 작업이 실패합니다.
복제본이 둘인 서비스는 core를 preferred affinity로 원하고 zone·노드 spread를 둡니다. 둘째 복제본이 Spot 노드에 있으면 그
복제본이 계속 응답합니다. 이 규칙은 soft라서 두 복제본이 같은 노드에 놓일 수 있습니다. 노드를 잃은 뒤에는
`kubectl get pods -A -o wide`로 복제본 위치를 확인합니다.
낮은 유휴 CPU만으로 production 기준 노드를 줄이지 않습니다. 2026-11-10의 실행 중 Pod 전체 requests는
addons·sidecar를 포함해 약 3.5 vCPU·21.5Gi입니다(Sandbox·tenant 앱 제외). 가장 큰 항목은 GitLab 5.8Gi, Argo CD 3.3Gi,
Prometheus 2.9Gi입니다. 노드 수를 바꿀 때는 이 합계와 노드 한 대 손실을 함께 계산합니다.
rolling surge와 순간 증가분은 `general` NodePool이 노드를 추가해 처리합니다.

## PostgreSQL

Documents를 포함한 일곱 서비스는 같은 `agent_platform` DB를 사용합니다.
풀은 생성 여부보다 실제 동시 접속 가능 상한으로 계산합니다. 각 프로세스의 명시된 풀 크기는 다음과 같습니다.

| 프로세스 | query | queue | readiness | 잠금·보조 | AI admission | 합계 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Studio web | 4 | 0 | 1 | content 4 | 0 | 9 |
| Memory web | 4 | 0 | 1 | background 2 | 0 | 7 |
| Knowledge web | 4 | 2 | 1 | 0 | 9 | 16 |
| Knowledge worker | 4 | 2 | 0 | 0 | 9 | 15 |
| Forge | 12 | 0 | 0 | 별도 pool 없음 | 0 | 12 |
| Models | 8 | 0 | 1 | lease 1 | 0 | 10 |
| Runway (EKS) | 4 | 0 | 1 | push lock 4 | 0 | 9 |
| Documents | 4 | 0 | 0 | readiness는 query pool 공유 | 0 | 4 |
| AgentOps console·Identity (각각) | 4 | 0 | 0 | readiness는 query pool 공유 | 0 | 4 |
| rovr (EKS) | 10 | 0 | 0 | leader lock은 query pool 공유 | 0 | 10 |

Studio schedule ticker는 HTTP만 호출하고 DB에 연결하지 않습니다. Memory의 dreaming·embedding index는 실행 중에만 전용 session
연결을 하나씩 사용합니다. Knowledge web과 worker는 각자 query·pg-boss·AI admission pool을 둡니다. 1시간 주기 platform retention은 worker에서만 query pool로 실행합니다.
worker health는 process-only입니다. Forge는 코드에 고정된 query pool 12개를 사용합니다.
OIDC refresh는 같은 pool로 lease 행을 갱신하고 외부 응답을 기다리는 동안 DB 연결을 잡지 않습니다. readiness도 같은 pool을 사용합니다.
Models readiness는 전용 연결 1개를 사용하므로 query pool이 포화돼도 probe가 연결을 기다리지 않습니다. lease 갱신도 전용 연결 1개를 사용합니다.

Models의 DB 작업은 사용량 예약·정산과 세션의 짧은 transaction이며 공급자 호출 동안 연결을 잡지 않습니다.
그래서 `DATABASE_POOL_SIZE`를 기본 16 대신 8로 주입합니다. 연결 대기는 `connectionTimeoutMillis`
5초 뒤 실패하므로 pool을 줄인 뒤 연결 대기 시간과 오류를 관찰합니다.

Knowledge AI admission pool9는 요청용8+정리/정책제어1 연결입니다. 전체8·batch4 제한은
공유 PostgreSQL에서 합산되며 interactive 용량을 남깁니다. pool을5로 줄이면 같은 프로세스의
batch4가 local admission 슬롯을 모두 점유할 수 있으므로 총량·batch 정책과 함께 조정해야 합니다.

| 환경 | 정상 최대 세대 | 2세대 rollout | 운영 여유 최소 | PostgreSQL 한도 |
| --- | ---: | ---: | ---: | ---: |
| EKS `eks-demo` | `Studio6×9+Memory6×7+Knowledge(2×16+15)+Forge2×12+Models2×10+Delivery2×9+rovr2×10+Console2×4+Identity2×4+Documents3×4 = 253` | 506 | 20 | 550 |

웹 Deployment는 `maxSurge: 100%`, `maxUnavailable: 0`이며 worker의 surge는 replica 수 이하입니다.
예산은 동시에 두 세대가 연결을 보유한다고 가정하며 테스트가 선언한 surge를 검사합니다.
종료 중인 Pod의 연결 해제와 연속 rollout은 별도 관측 대상입니다. 표를 실제 접속 수의 보장으로 해석하지 않습니다.
EKS에서 두 세대와 운영 여유를 제외한 추가 용량은 연결 24개입니다.

`test_production_capacity.py`는 선언된 서비스의 실제 렌더에서 HPA·worker replica·pool 값을 읽습니다.
템플릿이 읽는 모든 `<service>_maintenance`를 켠 상태에서도 재개 후 최대치를 검사하며, Runway와 Knowledge worker의 설정 증가가
DB 예산을 초과하면 실패합니다.
총합 숫자와의 일치 대신 실제 PostgreSQL 한도와 운영 여유를 비교합니다.

환경 변수로 정하지 않는 보조 pool의 근거는 각 서비스 원본입니다. 이 구조가 바뀌면 표와 검사를 함께 갱신합니다.

| 서비스 | 연결 소유 구조의 원본 |
| --- | --- |
| Studio | `agent-studio/src/infrastructure/db/client.ts`: query, content lock 4, readiness 1 |
| Memory | `agent-memory/src/infrastructure/database/client.ts`, `background-task-locks.ts`, `readiness-probe.ts`: query, background 2, readiness 1 ([v0.110.0 운영 계약](https://github.com/opspresso/agent-memory/blob/v0.110.0/docs/OPERATIONS.md)) |
| Knowledge | `agent-knowledge/src/infrastructure/database/client.ts`, `src/lib/composition/retrieval.ts`, `src/infrastructure/queue/document-ingestion-queue.ts`: query, AI admission, queue, web readiness 1 ([v0.69.2 운영 계약](https://github.com/opspresso/agent-knowledge/blob/v0.69.2/docs/OPERATIONS.md)) |
| Forge | `agent-forge/src/main.ts`, `src/infrastructure/database/refreshLeases.ts`: query 12를 공유 |
| Models | `agent-models/src/lib/config.ts`의 `maxDatabaseConnections`: query + readiness 1 + lease 1 ([v0.34.4 연결 상한](https://github.com/opspresso/agent-models/blob/v0.34.4/src/lib/config.ts)) |
| Runway | `agent-runway/src/lib/runtime.ts`, `config.ts`: query + push lock 4 + readiness 1 |
| AgentOps | `agentops/src/server/db.ts`: query pool 하나(readiness 포함). 세션 읽기와 설정 쓰기만 한다 |
| rovr | `charts/rovr/values.yaml`의 `ROVR_DATABASE_MAX_CONNS`: leader lock을 포함한 단일 pool |

rovr는 별도 DB를 사용하지만 같은 PostgreSQL instance에 연결하므로 위 예산에 포함합니다.
Runway의 tenant PostgreSQL은 EKS에서 별도 `delivery-pool`입니다. 리소스 생성·삭제의 관리자 연결과
배포 앱의 연결 수는 위 플랫폼 DB 예산에 포함되지 않으므로 별도로 계산합니다. 로컬 Compose처럼 같은 PostgreSQL
instance를 사용하면 두 예산을 합산해야 합니다. bootstrap·관리 작업의 동시 연결도 운영 여유 안에 들어가는지 확인합니다.

새 프로세스, HPA 상한, pool 크기를 바꾸면 함께 갱신합니다. 이전 rollout이 끝나기 전에 다음
rollout을 누적하지 않습니다. PostgreSQL `max_connections`·공유 메모리 설정 변경은 재시작이 필요합니다.
현재 shared buffers는256MB, work_mem은4MB입니다. `max_connections`가 모든 query의 메모리
상한을 보장하지는 않으므로 실제 쿼리 메모리·RSS·연결 대기 시간을 관찰합니다.

## MCP 위임의 인증 비용

2026-11-01 로컬 측정 기준이다(10 CPU, Studio·Memory 각 1 프로세스, 모델 fixture, 실행 전용 Memory 33건).

- 위임 recall 한 턴은 Memory MCP 요청 2~4회와 모델 호출 최대 3회를 만든다. 공유 DB transaction은 턴당 약 250~330회다.
  대부분은 Studio의 grant 발급과 사용자·정책 확인이다. 이 확인은 팀 소속과 비용 한도를 호출 시점 값으로 판정하므로 결과를 cache하지 않는다.
- Models는 호출 grant를 서명으로 검증해 Studio를 호출하지 않는다. Memory는 한 요청 안의 모델 호출에서 위임 확인을 반복하지 않는다.
- 기억이 있는 설치에서 동시성 24의 처리량은 약 12~15 recall/s, p50은 약 2초다. 이 조건의 상한은 Studio Node 프로세스 하나의 CPU다.
  실제 턴은 모델 지연이 지배하므로 이 수치는 사용자 지연이 아니라 처리 상한이다.
- Studio identity 한도는 호출 주소당 분당 6,000회다. Memory Pod 하나는 약 12 recall/s를 넘기면 introspection 429를 받고,
  `Retry-After` 동안 MCP 연결이 503으로 실패한다. 이 값을 넘는 지속 부하가 예상되면 Memory replica를 먼저 늘린다.

## Memory AI 요청 한도

recall은 embedding·rerank·판단 모델을 호출한다. 한도를 넘으면 오류 대신 키워드 검색으로 낮춰 응답하고
`AiRequestLimitExceededError` 경고를 남긴다. 아래 값은 Memory의 기본값이며 eks-demo도 이 값을 쓴다.
이 값은 Memory 설정이며 관리자가 콘솔 **설정 › Agent Memory › AI**에서 바꾼다.

| 설정 | 값 | 근거 |
| --- | ---: | --- |
| `AI_PROVIDER_MAX_CONCURRENCY` | 16 | Pod당. Models 호출 동안 DB 연결을 잡지 않는다 |
| `AI_PROVIDER_REQUESTS_PER_MINUTE` | 1800 | Pod당 약 10 recall/s |
| `AI_ORGANIZATION_REQUESTS_PER_MINUTE` | 3000 | 조직당 약 16 recall/s |
| `AI_USER_REQUESTS_PER_MINUTE` | 300 | 사용자당 약 100 recall/분 |

동시성 24 recall 576건의 응답은 이 값에서 모두 성공했다. 이 수치는 응답 성공률이며 의미 검색 비율이 아니다. 측정의 마지막 5분 로그에는 `AiRequestLimitExceededError` 경고가 88건 있었다. 이 포화 부하에서는 일부 recall이 키워드 검색으로 낮아지며 이는 의도한 동작이다.

## 실행 용량과 보존

`workspace_max_pods`는 Forge 실행 namespace의 Pod/Job 상한입니다. 실행 Pod는 일시적인 디스크를 사용하고 마지막 확정 checkpoint로 복원합니다.
EKS Pod당 4608Mi ephemeral storage 예약에 더해 이미지·호스트 로그 디스크가 필요합니다.
Workspace NodePool(`workspaces`)은 taint `agent-forge/workspace`와 앱의 toleration을 맞춰야 합니다.

기존 Studio DinD PVC는 보존하지만 daemon은 시작하지 않습니다. 기존 PostgreSQL·object storage·Neo4j
데이터를 새 서비스 namespace로 자동 복사하지 않습니다. PostgreSQL은 단일 StatefulSet이며
이 배포가 failover나 backup을 제공하지는 않습니다. 백업 복원과 실제 CNI 격리는 별도 검증합니다.
