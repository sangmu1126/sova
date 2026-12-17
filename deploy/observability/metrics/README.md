# Prometheus OTLP 시험 구성

이 구성은 Sova Collector가 정제한 표본 지표를 별도 저장하고, 저장소를 재시작한 뒤 같은 시점의 양쪽 표본을 읽는 단일 테넌트 시험용이다. 감사 이벤트는 기존 PostgreSQL 수신 경로로 계속 전송한다.

## 이미지 재현

- Prometheus 3.16.0 소스 `e2e28adeee2c5883d000fc82aca6008cfbf7e96d`.
- Go 1.27.4와 모듈 `golang.org/x/net@v0.62.0`, `golang.org/x/crypto@v0.58.1-0.20261009181718-2f1f834330b2`를 사용한다.
- 고정 소스에서 Go 모듈 체크섬을 검증하고 `CGO_ENABLED=0 GOOS=linux GOARCH=arm64 go build -mod=readonly -trimpath -tags netgo,remove_all_sd -o prometheus ./cmd/prometheus`로 빌드한다. 공식 배포판의 서비스 디스커버리와 웹 UI는 이 용도에서 사용하지 않는다.
- 승인된 바이너리와 원본 라이선스 파일만 이 Dockerfile에 전달한다. 실행 전에 아키텍처, 바이너리 및 이미지 식별자, 이미지 취약점 검사 기준일을 기록한다. 실제 운영 승인에는 배포 레지스트리와 서명 검증이 추가로 필요하다.

## 자격 시험

전용 Collector 및 Prometheus 이미지 ID와 격리 PostgreSQL 이미지를 `tests/qualification_postgres.py --suite telemetry`에 전달한다. `SOVA_TEST_PROMETHEUS_IMAGE`가 설정된 시험은 두 환경의 `/health` 표본을 보내고, 저장소를 재시작한 뒤 재시작 전 조회 시각을 다시 사용한다. Sova 이벤트 DB는 별도 연결로 확인한다. 준비 확인도 허용된 검증자 인증서를 사용한다.

기본 `web.yml`은 조회·수집 신원을 같은 테넌트의 시험 경계에 둔다. 권한을 분리하는 구성에서는 아래 프록시 설정을 사용한다.

[Prometheus 빌드 태그](https://github.com/prometheus/prometheus/blob/e2e28adeee2c5883d000fc82aca6008cfbf7e96d/README.md) · [Prometheus OTLP 안내](https://prometheus.io/docs/guides/opentelemetry/) · [Prometheus HTTPS 구성](https://prometheus.io/docs/prometheus/latest/configuration/https/)

## 등록 워크로드 경보

쿼리와 경보는 같은 테넌트·서비스·환경·자원·배포 지문에 묶인다. 운영 등록에서 현재 배포만 선택하고 최대 30일의 만료를 정한다. 비공개 입력 예시는 아래와 같다.

```json
{
  "version": 1,
  "tenant_id": "example",
  "bindings": [
    {
      "application_id": "orders",
      "environment_id": "source",
      "resource_id": "gateway",
      "deployment_digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "valid_until": "<운영자가 정한 미래 ISO-8601 시각>"
    }
  ]
}
```

1. 정의가 들어 있는 비공개 파일로 `python -m sova.service.prometheus_alert_rules --registration <파일> --output <새 파일>`을 실행한다. 생성 파일을 `/rules/workload-health.json`에 읽기 전용으로 배포한다.
2. `prometheus-alerting.yml`의 `rule_files`와 `alerting` 블록을 Prometheus 구성에 추가한다. Alertmanager의 서버 인증서와 Prometheus 송신용 인증서를 서로 구분한다.
3. 전용 Alertmanager에 `alertmanager.yml`과 `alertmanager-web.yml`을 적용한다. `/secrets/workload-alert-webhook-url`에는 운영자가 승인한 단일 HTTPS 수신 주소를 등록한다. 웹훅에서는 Alertmanager 송신 인증서의 허용된 신원을 검사한다. 한 인스턴스에는 같은 운영 담당 조직의 테넌트만 둔다. 테넌트가 서로 다른 담당 조직에 속하면 분리 배포와 방화벽으로 전송 영역을 분리한다.
4. 운영 환경에서 수신 지연과 실패, 재시도, 해제 전달을 확인하고 온콜 정책에 등록한다. 관측 저장소 및 경보 전달 경로를 배포한 뒤 경보가 사라졌을 때 평가기와 지표 스트림의 상태를 함께 확인한다.

최근 2분 동안 등록한 상태 확인 경로의 5xx 누적 지표가 증가했거나 스트림의 모든 표본이 사라지면 각각 평가한다. 기본 경로는 `/health`다. `/healthz` 같은 다른 고정 경로를 쓰는 앱은 경보 등록과 운영 조회의 `workload_health`에 각각 `health_route`를 같은 값으로 넣는다. Collector의 `allowed_routes`에도 같은 경로를 등록한다. 전체 URL·쿼리 문자열·동적 매개변수는 상태 확인 경로에 사용할 수 없다.

상담 앱은 등록에 `attachment_errors: true`를 추가하고 Collector에 첨부 경로 템플릿을 허용할 수 있다. 일반 상태 확인이 정상일 때도 첨부 요청 HTTP 5xx 경보가 별도로 나타난다. 이 경보에는 요청 경로의 실제 값이나 파일 식별자가 포함되지 않는다. 표본이 적으면 현재 서비스 오류율을 결정할 수 없으며, 경보가 없다는 화면도 업무 정상 판정과 별개다. 만료된 등록은 새 경보를 만들지 않는다. 콘솔은 현행 평가 표본을 함께 확인한 범위에서만 현재 경보를 보여 주며, 이 화면은 사람에게 전달된 알림의 영수증이나 변화 실행 권한을 제공하지 않는다.

[Prometheus 경보 규칙](https://prometheus.io/docs/prometheus/latest/configuration/alerting_rules/) · [Alertmanager HTTPS 및 웹훅](https://prometheus.io/docs/alerting/latest/configuration/) · [Alertmanager 0.35.1](https://github.com/prometheus/alertmanager/releases/tag/v0.35.1)

## 주문 대기 상태 수집

주문 접수 DB에는 한 테넌트와 실행에만 결속된 읽기 전용 역할을 만든다. 관측 서비스는 비공개 파일에 등록한 역할로만 접속하고, 수집 때마다 DB의 현재 권한과 주 서버 여부를 확인한다. 수집 실패는 HTTP 503으로 반환되고 `up`은 0으로 기록된다. 주문 수가 0인 정상 응답과 구분할 수 있다.

```sh
python -m sova.qualification.order_intake_observer --serve \
  --config /private/order-observer.json --host 127.0.0.1 --port 9444 \
  --cert-file /tls/queue-server.pem --key-file /tls/queue-server.key \
  --client-ca-file /tls/prometheus-scrape-client-ca.pem
```

Kubernetes에서는 주문 접수 배포의 관측 구성을 사용한다. 수집기만 네트워크 정책으로 허용하고 `queue-observer.internal`은 서버 인증서가 포함하는 Service 이름으로 바꾼다. 예시의 5초 수집 간격은 운영자의 탐지 목표에 맞춰 결정한다. [Kubernetes 관측 구성](../../kubernetes/order-intake/README.md#주문-대기-지표-추가)

```yaml
scrape_configs:
  - job_name: sova-order-intake
    scheme: https
    metrics_path: /metrics
    scrape_interval: 5s
    scrape_timeout: 4s
    sample_limit: 8
    body_size_limit: 16KB
    follow_redirects: false
    tls_config:
      ca_file: /tls/queue-server-ca.pem
      cert_file: /tls/queue-scraper.pem
      key_file: /tls/queue-scraper.key
      min_version: TLS12
    static_configs:
      - targets: ["queue-observer.internal:9444"]
        labels:
          sova_tenant_id: "registered-tenant"
          sova_application_id: "orders-service"
          sova_environment_id: "target"
          sova_order_run_id: "registered-run"
```

수집기 인증서를 발급하는 전용 CA는 다른 애플리케이션의 접근 인증에 쓰지 않는다. 관측 프로세스에 새 인증서·키·CA를 배치한 뒤 프로세스를 다시 시작한다. 한 관측 주소는 하나의 고정 실행에 연결하며 HTTP 요청에서 실행이나 테넌트를 선택할 수 없다. 계측에는 주문 ID, 고객, 금액, 영수증이 없다. [Prometheus TLS 수집 설정](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#tls_config)

감사 조회 화면에서 대기를 표시하려면 해당 앱의 운영 읽기 등록에 `order_intake`와 `prometheus_backend`를 넣는다. `order_intake`는 `environment_id`, `run_id`, UTC `valid_until`, `max_age_seconds` 네 필드를 사용한다. 네 가지 수집 레이블은 앱 등록과 실행의 값으로 지정한다. 한 실행을 가리키는 활성 수집 대상을 하나만 둔다. 운영 읽기 모델은 등록된 사설 조회 주소와 별도 클라이언트 인증서를 사용하고 15초 안에 수집된 한 시점의 표본만 표시한다. 같은 수집의 `up`과 `scrape_duration_seconds`도 필요하다. DB 관측 시각이 수집 종료보다 1ms 넘게 뒤면 미확인으로 표시하므로 DB와 Prometheus의 시계를 동기화한다. `max_age_seconds`는 DB 관측 시각의 허용 나이이며 2~120초 범위에서 수집 간격과 요청 시간을 고려해 지정한다. 수집이 끊기거나 DB 조회 권한이 회수되면 대기 건수 대신 미확인을 표시한다. [Prometheus 수집 지표](https://prometheus.io/docs/concepts/jobs_instances/)

서비스의 `SOVA_OPERATIONAL_READ_MODELS_FILE`에 아래 형식의 비공개 파일을 등록한다. 기존 읽기 모델이 있으면 해당 앱에 두 항목을 추가한다. 예시의 조회 주소, 사설 IP, CA 파일의 SHA-256, 범위와 만료 시각은 실제 등록 값으로 바꾼다. 조회 주소의 호스트명은 서버 인증서의 이름과 일치해야 한다. `certificate_file`과 `key_file`에는 조회 전용 자격을 연결한다.

```json
{
  "version": 1,
  "applications": [
    {
      "tenant_id": "registered-tenant",
      "application_id": "orders-service",
      "health": null,
      "cost": null,
      "prometheus_backend": {
        "origin": "https://queue-query.internal:9444",
        "network_address": "10.20.30.40",
        "ca_file": "/private/tls/query-server-ca.pem",
        "ca_sha256": "0000000000000000000000000000000000000000000000000000000000000000",
        "certificate_file": "/private/tls/audit-client.pem",
        "key_file": "/private/tls/audit-client.key"
      },
      "order_intake": {
        "environment_id": "target",
        "run_id": "registered-run",
        "valid_until": "2026-12-31T00:00:00Z",
        "max_age_seconds": 8
      }
    }
  ]
}
```

콘솔은 현재 수치가 없을 때 숫자를 비우고, 유효한 등록의 지표가 미확인이면 5초 뒤 다시 조회한다.

## 수집·조회 리스너 분리

- Prometheus는 프록시와 같은 Pod 또는 전용 컨테이너 네트워크 네임스페이스에서 `--web.listen-address=127.0.0.1:9090`으로 실행한다. 이 구성에서는 `--web.config.file`을 HAProxy 리스너의 TLS 설정으로 대체한다. 9090을 Service·호스트 포트로 게시하지 않으며 Prometheus 관리 API와 lifecycle API를 비활성화한다.
- `haproxy.cfg`를 읽기 전용으로 배포한다. 9443은 수집기 전용 발급자(`/tls/collector-ca.pem`)의 인증서를 요구하고 `POST /api/v1/otlp/v1/metrics`의 protobuf만 전달한다. 수집기의 OTLP HTTPS 주소를 이 리스너에 등록한다.
- 9444는 조회 전용 발급자(`/tls/observer-ca.pem`)의 인증서를 요구하고 두 GET 경로(`/api/v1/query`, `/-/ready`)만 허용한다. Sova 운영 읽기 모델의 `metrics_backend.origin`은 이 리스너를 가리킨다. 조회 자격은 서버의 운영 읽기 모델에만 주고 앱 사용자 권한은 기존 범위 결속 API에서 검사한다.
- 각 리스너의 서버 인증서·개인 키 묶음을 설정의 PEM 위치에 제공한다. 발급자를 역할 간 공유하지 않고 인증서의 SAN은 호출자가 사용하는 고정 HTTPS 이름에 결속한다. 노드·네임스페이스 경계와 서버 자격 관리는 배포자가 검증한다. 서로 신뢰하지 않는 고객은 별도 Prometheus와 네트워크 정책을 사용한다.

전용 실제 컨테이너 시험으로 역할 간 인증서 교환과 같은 리스너에서 금지된 읽기·쓰기·관리 요청, 다른 컨테이너의 backend 직접 요청을 차단했다. 허용된 수집과 조회는 계속 동작했다. Alertmanager는 최초 503 뒤 같은 경보를 재전송했고 해제도 전달했다. `local-dev-records/sova-alerting-20261207/trial-role-b`에 원본과 자원 정리 기록이 있다. 운영 발급자 회전·폐기·장애 복구와 여러 고객 부하는 별도 인수다. [HAProxy TLS·요청 ACL](https://docs.haproxy.org/3.0/configuration.html)

## 선택 가능한 조회 대체 저장소

운영 읽기 등록의 `prometheus_backend.fallback`에 별도 HTTPS 조회 주소와 CA 지문·전용 클라이언트 인증서 파일을 등록한다. 기본 주소와 다른 조회 서버여야 하며 사설 주소를 사용한다. 호스트 이름을 쓸 때는 등록된 사설 `network_address`와 서버 인증서 이름을 함께 검증한다. 양쪽에서 같은 수집 범위와 실행을 보관해야 의미 있는 대체 조회가 가능하다.

기본 저장소의 연결 불가, 시간 초과, 502·503·504 응답에만 같은 시각과 범위로 대체 저장소를 한 번 읽는다. 인증서 오류, 권한 거부, 정상 빈 응답, 미완전 응답은 그대로 표시한다. 대체 저장소 표본에도 같은 유효기간과 전체 레이블 검증을 적용한다. 유효한 대체 응답은 워크로드 지표와 주문 대기 화면에 표시하며, 만료하면 표본과 표시를 함께 숨긴다. 두 저장소의 합계를 더하거나 조회 전환을 운영 실행의 승인으로 사용하지 않는다.

`0fe72ff`의 실제 TLS PostgreSQL과 서로 다른 mTLS 자격의 Prometheus 두 대에서 기본 저장소를 중지한 뒤 등록한 대체 저장소가 새 주문 대기 표본을 반환했다. 이후 DB 관측 권한을 회수하자 대체 저장소로도 값을 읽을 수 없었다. 시험 9개를 통과했고 전용 자원을 제거했다. 두 저장소의 장기 청구·고객 장애 영역·경보 중복 제거는 이 시험 밖이다. 원문 `local-dev-records/sova-dec15-next.dGIJIc/metrics-pinned-fallback.GQUFvM/results`의 실행·저장소 시험 SHA-256은 `9672ddd10c097b77ba3bb6fb3ad0ac35383217bd175a18c5695312efef14cea5`, `86b3dba6fcef67e1d3439236a686c7cff3e5f74752ef4a3dc4cf8105cad75dff`다.
