# Sova control plane 배포

control plane은 이미지 하나(`deploy/service/Dockerfile`)를 세 가지 명령으로 실행한다.

쓰기 정지나 물리 복구 중에도 주문을 별도 DB에 접수하는 배포는 [Kubernetes 주문 접수 배포](order-intake/README.md)에 있다.

| 명령 | Kubernetes 객체 | 하는 일 |
|---|---|---|
| `sova-service migrate` | Job `sova-migrate` | 스키마 적용과 runtime role 권한 부여. 스키마 소유자 계정으로 실행 |
| `sova-service serve-api` | Deployment `sova-api` ×2, Service, PDB | HTTP API. OIDC bearer token으로 인증 |
| `sova-service run-worker` | Deployment `sova-worker` ×2, PDB | 승인된 handoff 실행 |

replica는 모두 상태가 없다. 등록, 계획, authority, lease, effect ledger는 DB에 있다. authority witness는 모든 replica가 함께 쓰는 Object Lock bucket이다.

S3 witness 기록을 추가할 때 버킷의 Object Lock과 버전 보존 설정을 먼저 조회한다. 쓰기 주체에는 지정 버킷의 `s3:GetBucketObjectLockConfiguration`과 `s3:GetBucketVersioning` 읽기 권한이 필요하다. 실제 기록은 반환된 버전으로 다시 읽어 내용과 잠금 기간을 대조한다.

사설 S3 witness는 `https://` 주소와 컨테이너에 마운트한 CA PEM의 절대 경로를 `ca_file`에 지정한다. API와 작업자 모두 같은 신뢰 파일을 사용한다. 연결할 때 서버 인증서와 호스트 이름을 검증한다.

원장 쓰기 클라이언트는 SDK 자동 재시도를 끈다. 응답이 유실되면 같은 객체 키의 버전 목록과 잠긴 기록을 조회한다. 쓰기 시도 ID, 본문, 보존 기간, 단일 버전이 모두 일치해야 PostgreSQL 결정을 확정한다. 409·412·권한 거부는 실패로 처리한다. 다른 시도의 기록이나 불명확한 결과는 해당 결정을 중단하고 기존 원장 불일치 복구 절차로 다룬다. 기존 작성 기록은 쓰기 시도 ID가 없어도 본문·버전·잠금으로 읽는다. [SDK 요청 횟수](https://docs.aws.amazon.com/boto3/latest/guide/retries.html#available-configuration-options)

## 구성

- `base/`: 환경에 무관한 매니페스트. namespace, 이미지, 설정값은 overlay가 정한다.
- `overlays/kind/`: 로컬 시험 환경(`infra/test-env`)용 overlay.
- 이미지 빌드: `SOVA_SECURITY_SRC=<고정 sova-security checkout> deploy/service/build-image.sh <image:tag> [--kind <cluster>]`.
  - 운영에서는 sova-security wheel을 사내 패키지 저장소에서 받는다.
  - 운영에서는 이미지를 digest로 고정한다.

## 운영자가 만드는 Secret

git에는 두지 않는다. 값은 파일로 mount되고, 환경 변수에는 경로만 들어간다.

| Secret | 키 | 내용 |
|---|---|---|
| `sova-database` | `runtime-dsn` | runtime role의 연결 문자열 (API, 워커) |
| | `migration-dsn` | 스키마 소유자의 연결 문자열 (migrate Job만 사용) |
| `sova-witness` | `config.json` | witness 저장소 설정. `endpoint`, `region`, `addressing_style`, `retention_seconds`, `mode`, 선택 항목 `access_key_id`·`secret_access_key`·`ca_file` |
| `sova-worker-evidence` | `key` | 워커 증거 서명 키. Ed25519, 32바이트 hex |
| `sova-execution` | `execution.json` 등 | 워커 어댑터 카탈로그와 그 파일들. 형식은 `src/sova/service/catalog.py` |

`sova-witness`에 접근 키가 없으면 Pod의 workload identity를 쓴다(IRSA, Workload Identity).

runtime role은 운영자가 만든다. 조건은 다음과 같다.

- 객체를 소유하지 않는다.
- RLS를 우회할 수 없다: `NOSUPERUSER NOBYPASSRLS NOINHERIT`.

## 설정 (ConfigMap `sova-config`)

| 키 | 값 |
|---|---|
| `SOVA_OIDC_ISSUER` | IdP 발급자 |
| `SOVA_OIDC_AUDIENCE` | IdP 수신자 |
| `SOVA_OIDC_JWKS_URL` | JWKS 주소. HTTPS만 허용. loopback 시험 발급자일 때만 예외 |
| `SOVA_TENANT_CLAIM`, `SOVA_ROLES_CLAIM`, `SOVA_ROLE_PREFIX` | tenant claim과 역할 claim. 기본값은 `sova_tenant`, `realm_access.roles`, `sova:` |
| `SOVA_WITNESS` | `s3://<bucket>`. 모든 replica가 공유하는 Object Lock bucket |
| `SOVA_TENANTS` | 워커가 맡는 tenant 목록 |
| `SOVA_LEASE_SECONDS` | 실행 lease 길이 |
| `SOVA_WORKER_STALL_SECONDS` | 진척이 없을 때 liveness가 실패하기까지의 시간. 한 단계의 최대 실행 시간이기도 하다. lease보다 길어야 한다 |
| `SOVA_RUNTIME_ROLE` | migrate가 권한을 주는 role |
| `SOVA_PLACEMENT_EVIDENCE_ISSUER` | 업무 데이터·백업·감사 로그의 위치를 확인하는 독립 검증자. API와 워커에 같은 값을 설정하고, 서명 키는 플랫폼 배포에 넣지 않는다. [위치 관측 운영 절차](../../docs/design/destination-parity.md#독립적인-데이터-위치-증거) |

DSN은 시작할 때 읽는다. Secret을 바꾸면 rollout restart가 필요하다. role 비밀번호와 service account token은 쓸 때마다 다시 읽는다.

## 애플리케이션 경로 권한

워커는 애플리케이션의 트래픽을 Service selector로 옮긴다. 권한은 애플리케이션 소유자가 자기 namespace에서 준다.

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: sova-route, namespace: orders}
rules:
  - {apiGroups: [""], resources: [services], resourceNames: [orders], verbs: [get, patch]}
  - {apiGroups: [""], resources: [pods], verbs: [list]}
  - {apiGroups: [discovery.k8s.io], resources: [endpointslices], verbs: [list]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: sova-route, namespace: orders}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: sova-route}
subjects: [{kind: ServiceAccount, name: sova-worker, namespace: sova-system}]
```

워커는 그 namespace를 Kubernetes 등록 문서로만 다룬다. 등록 문서에는 다음이 고정되어 있다.

- API 주소(`https://kubernetes.default.svc`)와 그 ClusterIP
- CA digest
- namespace UID

### 볼륨·세션 단위의 추가 권한

파일 상태(볼륨) 단위와 메모리 세션 단위는 위 경로 권한에 더해 다음 권한이 필요하다([ADR-0006](../../docs/adr/0006-file-state-and-session-units.md)). 이 권한도 애플리케이션 소유자가 자기 namespace에서만 준다.

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: sova-units, namespace: board}
rules:
  # writer 워크로드를 멈추고 다시 올린다
  - {apiGroups: [apps], resources: [deployments, statefulsets], verbs: [get, patch]}
  - {apiGroups: [batch], resources: [cronjobs], verbs: [get, patch]}
  - {apiGroups: [batch], resources: [jobs], verbs: [list]}
  # 볼륨: 목적지·복원용 claim, 짧게 사는 agent Pod와 그 프록시
  - {apiGroups: [""], resources: [persistentvolumeclaims], verbs: [get, list, create, patch, delete]}
  - {apiGroups: [""], resources: [pods], verbs: [get, list, create, delete]}
  - {apiGroups: [""], resources: [pods/proxy], verbs: [get, create, update]}
  # 세션: 원본 Pod에 붙이는 관찰 컨테이너와 그 출력
  - {apiGroups: [""], resources: [pods/ephemeralcontainers], verbs: [patch]}
  - {apiGroups: [""], resources: [pods/log], verbs: [get]}
```

- **agent Pod.** 고정된 Python 이미지에서 표준 라이브러리만으로 돈다. 다음 조건을 지키므로 restricted Pod Security를 통과한다.
  - non-root로 돈다(`run_as`).
  - capability를 모두 뺀다.
  - root 파일 시스템은 읽기 전용이다.
  - 서비스 계정 token을 마운트하지 않는다.
  - 한 시간이 지나면 스스로 끝난다.
- **이미지 가져오기.** 이미지가 노드에 없으면 받아 와야 한다. 사설 레지스트리를 쓰는 곳에서는 같은 digest를 미러링해 `agent_image`로 지정한다.
- **agent 키.** 워커의 Secret에 hex로 넣고 `agent_key_file`로 가리킨다. 어느 워커 replica든 같은 키로 agent와 통신한다.
- **NetworkPolicy.** API 서버의 Pod 프록시는 agent Pod의 8080 포트로 들어온다. 애플리케이션 namespace에 기본 거부 정책이 있다면, `app.kubernetes.io/managed-by: sova` Pod의 8080 수신을 허용해야 한다.
- **API 서버 → agent 구간.** 이 구간은 클러스터 네트워크의 평문 HTTP다. 검증된 전송 암호화를 요구하는 계약에서 이 단위는 실패로 측정된다. 선택지(port-forward 위 종단 TLS, Pod 네트워크 암호화)는 [구현 안내](../../docs/contract-foundation.md)의 볼륨 절에 있다.

### 저장소별 실행 설정 항목

워커의 실행 설정 파일(`SOVA_EXECUTION_FILE`)은 애플리케이션마다 `engine`과 그 엔진의 항목을 둔다. 자격 증명은 모두 mount된 파일 경로로만 받는다. 실행 설정 파일 자체에는 비밀을 넣지 않는다. 항목의 정확한 형식은 각 모듈 설명에 있다.

| engine | 모듈 | 비밀 파일 | 비고 |
|---|---|---|---|
| `postgresql` | `sova.service.catalog` | DB DSN, 역할 비밀번호 | `mode: offline_copy` 또는 `logical_replication` |
| `mysql` | 같음 | 연결 설정(JSON), 계정 비밀번호, 복제 계정 비밀번호 | `mode: replication`은 서버 복제 변경 캡처. 원본 계정이 전역 읽기 잠금을 못 걸면 `replication.snapshot: lockless`(모든 단위 테이블에 기본 키 필요, 그동안 목적지 서버는 다른 채널을 두지 않아야 함). TLS는 `ssl_ca`(호스트 검증 기본 켬) |
| `redis` | `sova.service.redis_execution` | 서버 설정(JSON), 사용자 비밀번호 | TLS는 `ssl_ca`. replica가 있으면 `replicas`에 모두 등록해야 한다(ACL은 노드마다 따로이고, 등록되지 않은 replica가 있으면 차단이 확정되지 않음). Sentinel이 지키면 `sentinels`(Sentinel 설정 파일들, master 이름). 클러스터면 서버 설정에 `"cluster": true`(워커가 모든 노드 주소에 닿아야 함) |
| `kafka` | `sova.service.kafka_execution` | 관리자·principal별 클라이언트 설정(JSON) | 연결 관련 키만 받는다. probe용 트랜잭션 ID 접두어(`probe_prefix`)를 각 producer에 허용해야 한다. TLS는 `security.protocol: SASL_SSL`과 `ssl.ca.location` |
| `rabbitmq` | `sova.service.rabbitmq_execution` | 브로커 설정(JSON), 사용자 비밀번호 | TLS는 `ssl_ca`. 관리자 자격 증명이 오가는 두 경로(AMQP, 관리 API)에 모두 쓰이므로, 관리 API 주소는 `https://`여야 한다 |
| `mongodb` | `sova.service.mongodb_execution` | 서버 설정(JSON), 사용자 비밀번호 | `mode: change_stream`은 change stream 변경 캡처(원본이 레플리카셋이어야 함, `catch_up_seconds`). TLS는 `tls_ca` |
| `kubernetes-volume` | `sova.service.volume_execution` | agent 키(hex), 다른 클러스터의 token | 앱 namespace 권한은 위 절 참고 |
| `kubernetes-session` | `sova.service.composite_execution` | 다른 클러스터의 token | 경로는 Service selector 또는 Gateway API HTTPRoute |
| `composite` | 같음 | 구성 요소의 것 | 볼륨·세션 구성 요소를 한 단위로 묶는다 |

PostgreSQL의 `logical_replication`을 배포할 때 `source_conninfo_file`에는 구독을 실행하는 목적지 DB에서 접근 가능한 원본을 등록한다. 연결에는 단일 호스트, 등록한 원본 DB명, 별도 복제 역할, `sslmode=verify-full`, 목적지에 마운트한 CA의 절대 경로가 필요하다. SCRAM을 사용할 때는 `passfile`을 마운트하고, 클라이언트 인증서 인증에는 `sslcert`와 `sslkey`를 지정한다. PostgreSQL이 구독 카탈로그에 연결 문자열을 저장하므로 `password`는 이 연결 설정에서 거부한다. 기본 연결 시간은 5초이며 최소 TLS 버전은 1.2다. 목적지 PostgreSQL 17에서는 파일 자격을 읽을 수 있는 구독 소유자와 구독 생성 권한을 확인한다. 관리형 목적지에서 이 권한을 제공하는지는 배포 전에 별도로 검증한다. [PostgreSQL 연결 설정](https://www.postgresql.org/docs/17/libpq-connect.html) · [구독 권한과 인증](https://www.postgresql.org/docs/17/sql-createsubscription.html)

이미 있는 구독은 등록한 연결 설정과 카탈로그 값이 일치할 때만 이어서 실행하거나 정리한다. 목적지 실행 역할은 이 비교를 수행할 수 있어야 한다. 비교는 DB 안에서 일치 여부만 반환하며 연결 문자열은 출력하지 않는다. 실제 TLS PostgreSQL 시험에서 구독 설정을 다르게 바꾸면 시작과 정리가 거부됐고 원본 복제 슬롯이 유지됐다. 등록한 설정으로 되돌린 뒤 복제를 이어서 확인하고 시험 자원을 정리했다. 시험 원문 실행 보고서의 SHA-256은 `7bf44d4e640d1c0b0eefea23b65d650f03430cb243b3729159925f6c9bef8a24`다.

원본 DB의 전용 복제 역할에는 직접 `CONNECT`를 부여한다. 이전이 쓰기를 막을 때 `PUBLIC`의 연결 권한도 회수한다. 역할에는 등록 테이블의 읽기 권한을 부여하고 쓰기 역할 멤버십과 테이블·시퀀스의 쓰기 권한을 제거한다. 기존 발행을 사용할 때는 등록한 `public` 테이블과 변경 종류가 모두 일치해야 한다. 행 필터, 열 제한, 스키마 단위 발행과 다른 테이블은 실행과 정리를 차단한다.

`937c1a0`에서 실제 TLS PostgreSQL 세 서버로 확인했다. 범위가 다른 발행 네 가지와 `PUBLIC` 접속에 의존하거나 주문을 쓸 수 있는 복제 역할은 초기 설정 단계에서 거부했다. 쓰기 차단 뒤 전용 역할의 새 TLS 연결, 초기 복사 뒤 신규 주문의 복제, 발행·슬롯·구독 제거를 확인했다. 실행 보고서 SHA-256은 `da6200cddfb65b83e1958234c710bf577745feb8328b6ab391ce632de6a1e39e`다.

`e356c24`의 후속 시험은 다른 DB의 동명 슬롯과 등록과 다른 발행·슬롯을 가리킨 구독을 그대로 보존했다. 실행 보고서 SHA-256은 `ea4f1573bcf8d063f8892fddb3684e24d8d45e4262a58ec1967a49546102574e`다. `ccbe43d`에서는 구독이 사라지고 미반영 주문이 남은 상태에서 WAL 슬롯과 발행을 보존하고 목적지 쓰기를 계속 차단했다. 수정 전에는 같은 회귀에서 발행과 슬롯이 삭제됐다. 수정 후 네이티브 핵심 시험은 172개 통과, 5개 별도 조건으로 생략했다. 실행 보고서 SHA-256은 `4b66660274263ad50556f6ff2b7c0968119c2ff2d659865369107269cd73f4ba`다.

쓰기 중지 전에 등록되지 않은 일반 계정의 쓰기 가능 여부를 조사한다. 등록 테이블의 열별 권한, 시퀀스 권한, 기존 세션과 `SET ROLE`로 쓸 수 있는 권한을 포함한다. 쓰기 가능 계정을 발견하면 해당 권한을 변경하지 않고 작업을 멈춘다. 원본 쓰기 차단 및 목적지 활성화 상태를 읽을 때도 확인하며, 목적지에서 예상 밖 계정이 쓸 수 있으면 경로를 전환하지 않는다. 데이터베이스 관리자와 플랫폼 슈퍼유저는 별도 운영 통제 대상이다. 함수 실행이나 외부 자동화 경로는 별도로 인수한다. [PostgreSQL 역할 멤버십](https://www.postgresql.org/docs/17/role-membership.html) · [권한 조회 함수](https://www.postgresql.org/docs/17/functions-info.html#FUNCTIONS-INFO-ACCESS-TABLE)

실제 TLS PostgreSQL에서 미등록 계정이 역할을 전환해 주문 금액을 바꿀 수 있으면 원본 쓰기를 멈추기 전에 보류했다. 별도의 목적지 미등록 계정이 쓸 수 있으면 원본 경로를 유지했다. 같은 네이티브 회귀에서 210개 통과, 조건부 시험 5개 생략을 확인했다. 실행 보고서 SHA-256은 `2c67474af8ee3db60c8f3a8099d0ed4e5919720f0b8a6576fe7bcf48b534e84d`다.

`058cea9`에서 분리한 PostgreSQL 17 세 대로 이 설정을 검증했다. 실제 publisher의 구독 연결에서 TLS를 확인했고 다른 호스트명은 거부됐다. 복제 역할에는 업무 테이블의 쓰기 권한이 없었으며 구독 카탈로그에 평문 비밀번호가 없었다. 최초 복사 뒤의 주문을 목적지에서 대조하고 publication·slot·subscription이 모두 해제됐는지 확인했다. 원문은 `local-dev-records/sova-dec15-production-BxRjzDff/subscription-real-tls.GhKZLf`이며 실행 보고서 SHA-256은 `55fb82f3b83ef784ad590d8870b2f07696949e7048a11d619b44f21d23763cd6`다.

경로 저장소(`route`)는 `kubernetes_service` 또는 `gateway_httproute`다(`sova.service.route_stores`). Gateway 경로의 표본 요청은 앱이 응답 헤더로 내는 쪽 표식을 HTTPS로 읽는다.

## 배포 순서

1. Secret을 만든다.
2. `kubectl kustomize overlays/<env> | kubectl apply -f -`
3. `sova-migrate` Job이 끝날 때까지 기다린다.
   - Job 이름에는 릴리스마다 suffix를 붙인다. Job template은 바꿀 수 없기 때문이다.
   - Job이 끝나기 전에는 API readiness와 워커가 대기한다. 이 릴리스의 스키마가 아직 없기 때문이다.

## 장애와 종료

| 상황 | 동작 |
|---|---|
| API `SIGTERM` | endpoint에서 빠진다(preStop 5초). 진행 중인 요청을 끝내고 종료한다 |
| 워커 `SIGTERM` | 현재 단계를 끝내고 lease를 놓는다. 다른 replica가 다음 단계부터 이어서 한다. 복구 절차는 필요 없다 |
| 워커가 단계 도중 사라짐 | lease가 만료되고, 사라졌다는 증명이 있어야 다른 워커가 복구 lease를 받는다. 그 단계는 다시 실행하지 않고 readback으로 결론을 낸다 |
| 워커가 같은 Pod 안에서 재시작 | 새 프로세스는 owner ID의 instance가 다르다. 자기 Pod의 이전 컨테이너가 멈췄음을 스스로 증명하고 복구한다 |
| 단계가 lease보다 김 | keeper thread가 lease를 갱신한다. `SOVA_WORKER_STALL_SECONDS`를 넘으면 갱신을 멈추고, liveness가 워커를 재시작한다 |

"사라졌다는 증명"은 둘 중 하나다.

- API에 그 이름과 UID의 Pod가 없다.
- 이전 owner가 같은 Pod의 이전 컨테이너다. kubelet은 컨테이너가 멈춘 뒤에만 다시 시작한다.

## 검증

`tests/integration/test_service_kubernetes.py`가 kind에 실제로 배포해 확인한다. 실행하려면 `SOVA_TEST_SERVICE_IMAGE`에 이미지를 지정한다.

- **배포**: 이미지와 base 매니페스트를 그대로 쓴다.
  - namespace는 Pod Security `restricted`다.
  - migrate Job이 빈 DB에 스키마를 적용한다.
- **인증**: Keycloak realm을 만든다. 역할은 `sova:<role>`, tenant는 사용자 속성(관리자만 수정 가능), audience mapper를 붙인다. 등록 → 증명 → 계획 → 승인 → 승인 실행을 HTTP로 한다.
- **장애 복구**: 워커들이 handoff를 경로 전환 단계까지 진행한다. 목적지 Pod가 아직 없어 전환이 대기하는 동안, lease를 가진 워커 Pod를 지운다.
  - 실측: lease(30초)가 만료된 직후 다른 워커가 복구 lease를 받았다(29.8초).
  - 경로 전환은 한 번만 발행됐고, readback으로 확정됐다.
  - handoff 완료까지 33.4초 걸렸다.
- **API 무중단**: 노드에서 Service로 요청을 계속 보내며 `rollout restart`를 한다. 실패한 요청은 없었다.

## 알려진 한계

- **kind의 NetworkPolicy 유실**: kind의 정책 엔진(kindnet)은 Pod가 시작하거나 멈출 때 새 연결을 가끔 버린다. 규칙이 Pod 상태를 늦게 따라가기 때문이다.
  - 측정: 정책이 있으면 재시작 약 절반에서 연결 시간 초과가 1건 났다. 정책이 없으면 5회 모두 0건이었다.
  - 그래서 무중단 측정은 정책을 지우고 한다.
  - 운영 CNI에서는 rollout 중 연결 유실 여부를 따로 확인해야 한다.
- **egress 정책은 overlay 몫**: DB, IdP, witness, 애플리케이션 API의 위치가 환경마다 다르다.
- **file witness는 다중 replica에 쓸 수 없음**: 모든 replica가 같은 파일을 봐야 해서 RWX 볼륨이 필요하다. 다중 replica 배포는 S3 Object Lock witness를 쓴다.
- **검증자 신뢰 공개는 API에 없음**: 공개는 두 사람의 관리 경로(`PostgresVerifierRegistry.publish`)로만 한다. API 권한을 탈취한 사람이 자기 키를 신뢰시키지 못하게 하려는 것이다.
