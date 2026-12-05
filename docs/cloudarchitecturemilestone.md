# RAD-2 · Cloud Architecture Milestone

> **담당:** Render Cloud Backend / PostgreSQL / 앱 API / Push 발송  
> **기준일:** 2026-11-25 · **프로젝트:** RETINA-4SN 홈 안심 방범문  
> **GitHub:** `rad2-cloud-backend` (별도 Repository)  
> **배포 URL:** https://rad2-cloud.onrender.com  
> **API 문서:** https://rad2-cloud.onrender.com/docs  
> **규칙:** `[x]`는 실행·로그로 확인한 작업만. 계획과 실제 구현을 반드시 구분한다.

## 지금 한눈에 보기

| 단계 | 하는 일 | 상태 |
|---|---|---|
| **M0** | 역할 분담·Pi↔Cloud 데이터 규격 합의 | 🟡 역할 공유, 데이터 규격 확인 필요 |
| **M1** | FastAPI를 Render에 배포 | ✅ 완료 |
| **M2** | PostgreSQL 구축 및 저장·조회 검증 | ✅ 핵심 완료 · 운영 기록 일부 남음 |
| **M3** | Cloud에서 Pi의 Alert를 받는 API | ⬜ **다음 작업** |
| **M4** | Pi → Cloud 실제 전송 연결 | ⬜ Pi 담당과 공동 |
| **M5** | Flutter용 Cloud 조회·인증 API | ⬜ 미착수 |
| **M6** | 휴대폰 Push 알림(FCM) | ⬜ 미착수 |
| **M7** | 사진 업로드·보관·조회 | ⬜ 미착수 |
| **M8** | 실제 장비 통합·시연 검증 | ⬜ 미착수 |

**현재 확인된 기능:** 공개 `/health`, Render PostgreSQL 연결, 6개 Table 생성, 테스트 Event INSERT/SELECT, 중복 방지 및 `label=NULL`, 재배포 후 데이터 유지.  
**아직 구현되지 않은 기능:** Pi에서 Event 수신, 앱용 Event 조회/Pairing, 실제 JPG 업로드, FCM Push, Cloud WebSocket Relay.

---

## M0 · 팀 간 역할과 데이터 형식 합의 🟡

- [x] **담당 구분 공유:** Pi 담당은 Alert를 **보내고**, 나는 Cloud에서 **받아 DB 저장**, Flutter 담당은 Cloud API를 **호출**한다.
- [x] Render 주소와 예시 Event JSON을 팀에 전달했다.
- [ ] Pi 담당이 실제 생성할 Event JSON의 필드·타입을 확인한다. 예: `device_id`, `edge_event_id`, `kind`, `person`, `t`, `situation`, `prob`, `abnormal`, `photo`, `details`.
- [ ] `camera`/`final` Event ID 규칙 및 재전송 시 같은 ID 유지 여부를 합의한다.
- [ ] Flutter 담당과 Cloud API 응답 형식 및 우선 화면(이벤트 목록·상세·실시간 위치)을 확인한다.

**완료 기준:** 서로가 동일한 데이터 규격을 보고 송신/수신 코드를 독립적으로 개발할 수 있다.  
**주의:** 기존 `도어 레이더 파이 서버 API.md`는 *로컬 Pi용* 명세다. Cloud 전환은 아직 개발 중.

## M1 · Render FastAPI 배포 ✅

- [x] Cloud Backend를 `rad2-cloud-backend` 별도 GitHub Repository로 분리했다.
- [x] Render Free Web Service 배포 및 Repository 연결 변경에 성공했다.
- [x] `/health`와 `/docs`를 PC 및 LTE/5G에서 확인했다.
- [x] Git에서 `.venv`, `.env` 제외 설정을 확인했다.

**완료 기준 달성:** `https://rad2-cloud.onrender.com/health`가 정상 응답한다.

## M2 · PostgreSQL 구축 ✅ (핵심 완료)

- [x] Render PostgreSQL Free 생성, `DATABASE_URL` 환경변수 등록.
- [x] FastAPI에서 `SELECT 1` 실행 → `PostgreSQL connection OK` 로그 확인.
- [x] `devices`, `events`, `app_tokens`, `photo_acks`, `settings`, `push_tokens` Table 생성.
- [x] `(device_id, edge_event_id)` 중복 방지 제약 및 `label NULL` 저장 확인.
- [x] 테스트 Event `배회` INSERT/SELECT 및 재배포 후 유지 확인.
- [x] 테스트용 Start Command를 다시 정상 Uvicorn 명령으로 복구했다.
- [ ] **운영 메모:** 무료 PostgreSQL 만료일과 DB 수동 백업 방법 기록.

**검증 근거:** `[SUCCESS] Database schema applied`, `[SUCCESS] Database smoke test passed`, `PostgreSQL connection OK (SELECT 1)`.  
**주의:** DB를 만들었다고 Pi→Cloud Event API가 생긴 것은 아니다.

## M3 · Pi Event를 받는 Cloud API ⬜ **지금 할 일**

- [ ] **M3-1.** Pi 담당과 Event JSON 형식을 확정한다. (*회신 전에는 현재 예시로 Mock 테스트 가능*)
- [ ] **M3-2.** Render에 **장치 인증용 Secret**을 등록한다 (비밀번호를 Git/단톡에 올리지 않기).
- [ ] **M3-3.** FastAPI에 `POST /api/device/events`를 구현한다.
- [ ] **M3-4.** 받은 Alert를 PostgreSQL `events`에 저장하고, 같은 ID 재전송 시 중복 저장되지 않게 만든다.
- [ ] **M3-5.** Windows PowerShell에서 테스트 JSON을 POST해 저장·응답을 확인한다.
- [ ] **M3-6.** 인증 실패, 잘못된 JSON, 중복 전송, `final` Event 갱신을 시험한다.

**완료 기준:** Windows가 보낸 Alert JSON이 `rad2-cloud`에 도착해 DB에 1건으로 저장된다.  
**결과물:** 작동하는 `/api/device/events`, 요청·응답 예시, 테스트 로그.

## M4 · Pi → Cloud 실제 연결 ⬜ (Pi 담당과 공동)

- [ ] Pi 담당이 기존 분류기·Camera를 연결하고 Alert를 보낼 코드를 준비한다.
- [ ] Pi 담당에게 Cloud URL, 확정 JSON 규격, 인증 Header 사용법을 전달한다. **DB 비밀번호는 전달하지 않는다.**
- [ ] 실제 Pi에서 테스트 Event를 전송하고 Render DB에 기록되는지 확인한다.
- [ ] 인터넷이 끊겼을 때 분류기가 멈추지 않고, 미전송 Event가 재시도되는지 확인한다.

**완료 기준:** Pi → Render → PostgreSQL 이벤트 저장 성공.  
**담당 경계:** 친구는 **보내는 코드**, 나는 **받는 API/DB**.

## M5 · Flutter에서 Cloud Event 조회 ⬜

- [ ] 기존 앱 API 문서를 참고해 Cloud용 Pairing/인증 방식을 Flutter 담당과 맞춘다.
- [ ] `GET /api/events`, `GET /api/events/{id}` 등을 구현해 DB 이벤트를 제공한다.
- [ ] `POST /api/events/{id}/label`은 `{"situation": null}` 되돌리기를 지원한다.
- [ ] Flutter 담당이 Render URL로 요청하고, LTE/5G에서 목록·상세가 나타나는지 확인한다.

**완료 기준:** 다른 네트워크의 Flutter 앱에서 실제 저장된 Event를 조회한다.

## M6 · 휴대폰 Push Notification ⬜

- [ ] Flutter 담당과 Firebase Project·FCM Token 등록 방식을 합의한다.
- [ ] Cloud에 앱 FCM Token 저장과 서버 측 FCM 발송 기능을 구현한다.
- [ ] 테스트 `배회` Event 저장 후 휴대폰에 Push가 오는지 확인한다.
- [ ] 같은 Event 재전송으로 중복 알림이 발생하지 않도록 검증한다.

**완료 기준:** Wi-Fi 밖 LTE/5G에서도 테스트 이상행동 Push 도착.

## M7 · 사진 저장·업로드·조회 ⬜

- [ ] JPG를 저장할 **별도 Object Storage**를 선정하고 Private 저장소를 생성한다. (PostgreSQL에 JPG 원본 직접 저장하지 않음.)
- [ ] Pi에서 촬영한 JPG를 Cloud에 업로드하는 API를 구현한다.
- [ ] 인증된 Flutter 앱에서 이벤트의 사진을 조회한다.
- [ ] 업로드 실패 시 Pi 원본 보관, 업로드 성공 후 정리 정책을 확인한다.

**완료 기준:** Pi 촬영 JPG가 Cloud에 저장되고 Flutter에서 열린다.  
**MP4:** 필요하면 이후 별도 확장.

## M8 · 최종 통합 시연 ⬜

- [ ] 실제 Radar → Pi 분류 → Render DB 기록이 연결된다.
- [ ] 이상행동 발생 → 휴대폰 Push가 나타난다.
- [ ] 앱에서 Event/사진 조회가 가능하다 (시연에 포함할 경우).
- [ ] 시연 전 Render 절전 상태 해제, DB 만료일, 휴대폰 알림 권한을 확인한다.
- [ ] 필수라면 Cloud WebSocket 실시간 Frame Relay와 원격 명령은 **별도 범위**로 개발·검증한다.

**최종 완료 기준:** 교수님 앞에서 실제 감지 → Cloud 저장 → 휴대폰 알림을 재현한다.

---

## 오늘의 바로 다음 작업

**M3-1 → M3-2 → M3-3 순서.** 친구가 JSON 필드를 확인해 주면 그대로 계약을 고정하고, 그동안 Cloud에서 Mock JSON을 받는 수신 API부터 구현한다.

- **Cloud 주소:** https://rad2-cloud.onrender.com
- **새로 만들 Endpoint:** `POST /api/device/events` (**현재 미구현**)
- **현재 동작 확인 가능:** `GET /health`, `GET /docs` (Swagger UI, `/health`만 실제 등록됨)

## 짧은 진행 기록

| 날짜 | 한 일 | 검증/남은 점 |
|---|---|---|
| 2026-11-25 | Render FastAPI 배포 및 별도 Repo 분리 | `/health`, `/docs` 확인 ✅ |
| 2026-11-25 | PostgreSQL 연동·6개 Table 생성 | `SELECT 1`, Schema 성공 ✅ |
| 2026-11-25 | 테스트 Event Seed/Verify | `배회`, `label NULL`, 중복 방지·재배포 유지 ✅ |
| 2026-11-25 | Pi 담당과 역할 및 예시 JSON 공유 | 형식 최종 합의 대기 ⏳ |

> **체크 기준:** 로컬 코드 작성과 Render 배포/실제 기기 검증을 혼동하지 않는다. M3~M8은 아직 완료되지 않았다.
