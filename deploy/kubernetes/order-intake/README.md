# Kubernetes 주문 접수 배포

접수기는 등록한 고객의 주문을 별도 TLS PostgreSQL에 저장하고 접수증을 반환한다. 집행기는 같은 접수 원장에 기록된 주문을 읽고 현재 업무 경로의 HTTPS API로 전달한다. 고객의 접수 토큰은 접수기에, 업무 API 토큰은 집행기에 마운트한다. 접수기는 `/order-intake`와 상태·준비 확인 경로를 제공한다. 업무 API `/orders`는 집행기가 등록한 주소에서 호출한다.

## 배포 입력

전용 네임스페이스에 접수 DB와 업무 경로를 등록한다. [접수 스키마를 설치하고 서로 다른 DB 역할을 등록](../../../src/sova/qualification/order_intake.py)한다. 접수 역할은 주문 추가·조회, 집행 역할은 조회와 임대·결과 갱신을 받는다. 동일한 테넌트와 실행 ID로 양쪽 역할을 등록한다. 접수 DB 연결 문자열은 `sslmode=verify-full`과 `sslrootcert=/run/sova/intake/db-ca.pem`을 사용한다. 기본 구성에는 비밀번호 기반의 전용 접속 역할을 넣고, 클라이언트 인증서를 사용하는 설치에서는 그 파일을 해당 Secret의 `items`에 추가한다.

| Secret | 필수 키 |
| --- | --- |
| `sova-intake-gateway` | `config.json`, `intake-dsn`, `db-ca.pem`, `client-token`, `tls.crt`, `tls.key`, `gateway-ca.pem` |
| `sova-intake-dispatcher` | `config.json`, `intake-dsn`, `db-ca.pem`, `upstream-token`, `upstream-ca.pem` |

접수기의 HTTPS 인증서에 서비스의 전체 DNS 이름과 Pod 내부 검사용 `localhost`를 넣는다. 서비스는 `sova-intake-gateway`의 ClusterIP 포트 443을 사용한다. 컨테이너의 준비 확인은 신뢰 CA와 호스트명을 검증하고 현재 접수 역할의 DB 권한을 확인한다. 집행기의 준비 확인은 주문을 집행하지 않고 등록된 DB 역할의 권한을 읽는다. [Kubernetes 준비·생존 확인](https://kubernetes.io/docs/concepts/workloads/pods/probes/)

접수기의 `config.json` 예시

```json
{
  "tenant": "registered-tenant",
  "run": "registered-run",
  "client_customer": "registered-customer",
  "client_token_file": "/run/sova/intake/client-token",
  "intake": {
    "dsn_file": "/run/sova/intake/intake-dsn",
    "capacity": 256,
    "window_seconds": 300
  }
}
```

집행기의 `config.json` 예시

```json
{
  "tenant": "registered-tenant",
  "run": "registered-run",
  "origin": "https://orders-origin.internal",
  "ca_file": "/run/sova/intake/upstream-ca.pem",
  "token_file": "/run/sova/intake/upstream-token",
  "intake": {
    "dsn_file": "/run/sova/intake/intake-dsn",
    "capacity": 256,
    "window_seconds": 300
  }
}
```

운영 오버레이에서 `sova-service`를 검증한 이미지 digest로 고정하고 네임스페이스를 지정한다. 기본 NetworkPolicy가 두 워크로드의 수신과 송신을 차단한다. 정책을 지원하는 CNI에서 다음 통신을 별도의 허용 규칙으로 추가하고 실제 거부와 연결을 검증한다. [Kubernetes 네트워크 정책](https://kubernetes.io/docs/concepts/services-networking/network-policies/)

| 출발 | 대상 |
| --- | --- |
| 등록된 고객 진입점 | 접수 서비스 HTTPS |
| 접수기·집행기 | 지정한 접수 DB의 TLS 포트와 클러스터 DNS |
| 집행기 | 등록한 업무 경로 HTTPS |

컨테이너는 Kubernetes 서비스 계정 토큰을 마운트하지 않는다. 초기 컨테이너가 한 Secret 세대에서 필요한 파일을 메모리 볼륨으로 복사한다. 실행 컨테이너는 UID `10001` 소유의 `0600` 사본을 읽기 전용으로 마운트한다. 자격을 교체할 때는 새 Secret 버전으로 Pod를 교체한다. 이전 작업자에서 확인되지 않은 집행은 기존 임대가 끝난 뒤 새 작업자가 업무 영수증을 조회해 이어간다. [집행기 종료 뒤 영수증 복구 기록](../../../docs/development/six-theme-acceptance-2026-12-16.md#12월-18일--목적지-주문-커밋-뒤-집행기-종료와-영수증-복구)

## 주문 대기 지표 추가

관측을 포함할 때는 고객 오버레이의 `resources`에서 기본 경로를 `deploy/kubernetes/order-intake-observed`로 바꾼다. 이 구성에는 기본 접수기·집행기와 함께 `sova-intake-observer` Deployment와 사설 ClusterIP Service가 들어 있다. 같은 오버레이의 이미지 고정과 네임스페이스 설정을 세 워크로드에 적용한다. [Kustomize 리소스 구성](https://kubernetes.io/docs/tasks/manage-kubernetes-objects/kustomization/)

- `sova-intake-observer` Secret의 `config.json`에 같은 `tenant`, `run`, `intake` 설정과 `require_metrics_projection: true`를 넣는다. 관측기 배포는 이 값이 없거나 `false`이면 시작을 거부한다. 배포 전에 스키마를 갱신하고 별도의 `metrics_only=True, dispatch=False` 로그인을 등록한다. `intake-dsn`은 이 로그인과 `db-ca.pem`을 사용한다. 이미 주문 조회를 위해 등록한 로그인은 접수 스키마의 해당 역할을 유지하므로 관측기에 전용 로그인을 새로 발급한다.
- `tls.crt`와 `tls.key`에는 `sova-intake-observer.<namespace>.svc.cluster.local`의 서버 인증서와 키를 넣는다. `collector-ca.pem`에는 이 관측을 수집할 Prometheus의 클라이언트 인증서를 발급한 전용 CA만 넣는다. 수집기 키는 관측 Pod에 마운트하지 않는다.
- 준비 상태는 주문 행을 집계하지 않고 현재 주 DB에서 해당 실행에 필요한 읽기 권한을 확인한다. 관측 자격이 회수되거나 과도한 권한이 추가되면 Pod가 준비 상태를 잃고 Service 대상에서 빠진다. 실행 중인 관측기는 자격이 회복되면 다시 준비 상태로 돌아온다. [Kubernetes 준비·생존 검사](https://kubernetes.io/docs/concepts/workloads/pods/probes/)
- 관측기의 수집 요청과 준비 검사는 각각 읽기 전용 DB 연결 한 개를 사용한다. 접수기·집행기의 설정에 있는 연결 풀 크기를 복사해도 관측기에서는 풀을 열지 않는다.
- 기본 차단 정책에 등록한 수집기 Pod에서 관측기로 TCP 9444, 관측기에서 DB TLS와 클러스터 DNS로 연결하는 규칙을 추가한다. DNS 이름, 서버 CA, 수집기 클라이언트 인증서를 Prometheus의 HTTPS `/metrics` 대상에 등록한다. [Prometheus 수집 설정](../../observability/metrics/README.md#주문-대기-상태-수집)
- Kubernetes 준비 확인은 리스너를 확인한다. DB 연결이나 권한에 문제가 생기면 `/metrics`가 `503`을 반환해 Prometheus가 `up=0`으로 기록한다. 주문이 0건일 때는 신선한 표본에서 0을 읽는다.

전용 kind에서 서비스 DNS의 TLS, 역할 분리, 접수기의 업무 경로 접근 차단을 확인했다. 실제 PostgreSQL 복구 중 접수한 주문 세 건은 목적지에서 확정됐고, 접수기 롤아웃 뒤 같은 영수증을 읽었다. [배포 검증 원문](../../../docs/development/six-theme-acceptance-2026-12-16.md#12월-18일--kubernetes-접수기와-집행기-배포)
