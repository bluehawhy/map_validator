# 아키텍처

## 데이터 흐름

```text
[Windows 업무 프로그램]
   └─ 사용자가 교차로 선택 → [로드뷰 열기 버튼 탐색/클릭]
                                ↓
                         [별도 로드뷰 창]
                                ↓ W/S 앞뒤 이동만
                         [시점별 화면 캡처]
                                ↓
             [선택적 도로 영역 분할과 좌·우 후보 표시]
                                ↓
                 [증거 PNG + JSON + 사람의 대조 검수]
```

업무 프로그램의 2D 선형(하늘색 진입, 파란색 진출, 주황색 교차점 연결)은 검수자가 기대하는 방향을 읽는 기준이다. 현재 자동화 흐름은 이 선형을 읽거나 로드뷰와 비교하지 않는다. 사용자가 캡처와 2D 화면을 직접 대조한다.

## 모듈 경계

- `src/platform/windows.py`: Windows 창 검색·활성화, 템플릿 버튼 클릭, W/S 입력, 캡처.
- `src/analysis/roadview/road_analysis.py`: SegFormer 도로 영역 분할, 좌·우 후보 ROI와 오버레이 산출.
- `src/core/cli.py`: 옵션 해석, 작업 순서 실행, 이미지 및 JSON 저장.
- `ui/`: PyQt6 제어창, 설정 입력, 백그라운드 실행, 상태·로그 표시. 핵심 자동화 로직은 `src/`를 호출한다.
- `docs/`: 컨셉, 요구사항, 구조, 조작 및 개발 계획.

UI와 CLI는 가능한 한 같은 핵심 모듈을 호출한다. UI 전용 코드를 분석 엔진에 넣지 않는다.

## AI 분석의 의미와 한계

초기 모델은 `nvidia/segformer-b0-finetuned-ade-512-512`다. 모델이 도로로 분류한 픽셀을 바탕으로 화면 좌·우의 후보를 표시한다. 이것은 좌·우회전 차로를 식별하거나, 교차로 연결 여부·회전 가능 여부를 확인하는 모델이 아니다. 주차장, 본선, 곡선, 가림, 원근 때문에 오탐·미탐이 생길 수 있다. 최종 판정은 항상 사람이 한다.

## 조작 안전장치

1. 창 제목이 맞지 않으면 마우스 클릭과 키 입력을 중단한다.
2. 버튼 템플릿 유사도가 기준보다 낮으면 클릭하지 않는다.
3. 이동 입력은 W/S만 허용하고 횟수와 누름 시간을 제한한다.
4. 기본 이동은 없음이며 좌우 시점 회전은 수행하지 않는다.
5. 중지 요청과 PyAutoGUI FAILSAFE를 제공한다.
6. 업무 프로그램에 검수 결과를 자동 입력하거나 저장하지 않는다.

## 확장 순서

먼저 캡처 수집과 사람의 판정이 안정적으로 반복되도록 한다. 이후 별도 합의와 표본 검증을 거쳐 2D 선형 추출 또는 검수 UI를 확장한다. 자동 최종 승인 기능은 범위에 포함하지 않는다.

## 최신 추가 데이터 흐름 (2026-11-16)

```text
[기존 단계별 4단계 WGC] ──> [input_tool/roadview 항목별 후보 인식]
                                           │
                                           └──> [comparison 항목별 판정] ──> 기존 staged_analysis.json
[개별 input_tool WGC] ──> [빨간 점 후보] ──> [주변 시안색 선 후보]
                                           └──> individual_analysis.json + 근거 이미지
```

도로 ID·각도·역할은 데이터 속성으로 분리하며, 현재 4단계 촬영으로 각도를 자동 계산하지 않는다. 이전 문서의 "색상 선형을 자동으로 읽지 않는다"는 서술은 현재 구현과 맞지 않는다. 현재는 **색상 경로 후보를 추출하지만 2D↔3D 정밀 정합이나 도로 연결 확정 기능은 아니다**. 개별 빨간 점 탐지도 시험 단계이다.

상세: [FEATURE_ANALYSIS_REFACTOR.md](FEATURE_ANALYSIS_REFACTOR.md)


## 로그 레벨 및 출시 정책

| 레벨 | 용도 | 출력 |
|---|---|---|
| TRACE (5) | 후보별 RGB/굵기, 픽셀·연결 좌표, 상세 비교·탈락 사유 | 개발 로그 파일만 |
| DEBUG (10) | 검출 단계와 집계, 병합·경로 후보, WGC/Win32 조회, 진행 상태 | 개발 파일·콘솔·UI |
| INFO (20) | 실행·작업 시작/완료, 저장, 검수 결과 요약 | 개발·출시 |
| WARNING (30) | 복구 가능한 오류, 촬영/수동 조회 실패, 분석 보류·한도 | 개발·출시 |
| ERROR (40) | 작업 실패 및 예외 | 개발·출시 |
| CRITICAL (50) | 프로그램 계속 실행이 어려운 치명적 오류 | 개발·출시 |

- 소스 개발 실행은 기본 TRACE, frozen 실행 파일은 기본 INFO. `MAP_VALIDATOR_LOG_LEVEL`로 덮어쓸 수 있으며, 배포가 frozen 방식이 아니면 출시 런처에서 반드시 INFO로 지정한다. 잘못된 값은 INFO로 대체한다.
- TRACE는 파일 전용이며 콘솔 및 UI는 최소 DEBUG(출시 INFO). UI는 최근 1,000개 문서 블록만 보존하고 전체 세션 파일은 기존 실행별 이름으로 유지한다. 로그 복사는 화면에 남은 내용만 복사하며 전체 로그는 로그 폴더에서 확인한다.
- 레벨은 로그 출력에만 적용한다. 분석 결과 JSON, 원본 PNG, 후보 정보 및 검수 결과는 그대로 저장한다. 후보별 RGB/굵기 로그 문자열 변환은 TRACE일 때만 수행한다.
- 후보 RGB 진단 실패는 분석당 WARNING 집계와 DEBUG 상세 예외로 분리한다. 자동 선택 조회의 일시 실패는 DEBUG, 수동/촬영 직전 조회 실패는 WARNING으로 남긴다. 개별 후보 탈락은 정상 분석 과정이므로 WARNING/ERROR가 아니다.


## 현재 소스 구조 (2026-12-04)

```text
map_validator/                 # 저장소 루트
├── main.py                    # GUI 실행 / --cli 명시 시 기존 CLI
├── src/                       # UI 독립 기능
│   ├── core/                  # 로깅, CLI
│   ├── platform/              # Windows 창/COM
│   ├── capture/               # WGC, 개별/단계별 촬영
│   ├── analysis/
│   │   ├── input_tool/        # 색상·차선·정지선·화살표·P-I-E
│   │   └── roadview/          # 도로뷰 인식 및 점수
│   ├── geometry/              # 공통 선형/도로 형상
│   ├── comparison/            # 검수 항목별 비교
│   ├── intersection/          # 도로 모델
│   ├── review/                # 검수 단계 및 분석 조합/근거
│   └── storage/               # 기록 조회/저장 분석
├── ui/
│   ├── screens/               # 메인 창 및 탭 조합
│   ├── dialogs/               # 대화상자
│   ├── widgets/               # 근거 이미지, 후보 레이어, 개별 검수 컨트롤
│   ├── controllers/           # 작업 스레드, 선택 감시
│   ├── resources/             # QSS 스타일
│   └── run_ui.bat             # main.py 호출
├── tests/                     # 기능별 unittest 패키지
│   ├── analysis/
│   ├── capture/
│   ├── core/
│   ├── review/
│   ├── storage/
│   └── ui/
├── docs/
├── assets/
└── config.example.yaml
```

- 실행: 저장소 루트에서 `python main.py`. 기존 명시적 CLI는 `python main.py --cli ...`로 실행한다. STA 및 세션 로깅 설정은 main.py에서 UI/Win32 모듈 로딩 전에 적용한다.
- 기능 모듈은 `src.*`, 화면 모듈은 `ui.*` 절대 import로 구분한다. UI는 src를 호출하고 src는 UI를 import하지 않는다. 기존 모듈 이름과 검출 알고리즘/저장 스키마는 유지한다. 메인 창 내부 탭 조합은 기존 동작을 보존한다.
- 기존 결과 폴더, `config.yaml`, `assets/`, `logs/`는 이동하지 않는다. 색상 설정 JSON은 해당 검출 모듈 옆, QSS는 ui/resources에 둔다.
- Windows에서 기존 대문자 UI 폴더가 남으면 Git의 대소문자 처리 영향을 받을 수 있다. 로컬 변경 및 config.yaml/결과를 먼저 보존하고 새 경로가 정상 체크아웃됐는지 확인한다.
- 테스트 실행: `python -m unittest discover -s tests -t . -v`. 합성 이미지/임시 폴더 기반이며 WGC, 실제 업무 창 제어, AI 모델 다운로드는 테스트에서 수행하지 않는다. PyQt6 미설치 시 UI 위젯 import 테스트는 건너뛴다.


## Bluewaikiki Server 테스트 작업

- `.github/workflows/test_all.yml`의 `Test All · Map Validator regression tests`를 수동 실행한다. `BW_ACTION_TYPE: test`, Ubuntu/Python 3.12 작업이며 배포, Windows 창 조작, 모델 다운로드를 하지 않는다.
- 서버의 메인 액션은 `DASHBOARD_SOURCE_ROOT`(기본 `~/source`) 아래 Git 저장소를 검색한다. Map Validator 저장소가 없으면 먼저 해당 폴더에 clone하고 대시보드 메인 액션에서 워크플로 새로고침을 실행한다. 이미 등록된 프로젝트 액션을 사용하는 경우에는 연결된 GitHub 브랜치의 목록을 새로고침한다.
- `requirements-test.txt`는 Linux/Windows에서 사용할 수 있는 테스트 전용 의존성이다. Windows 전용 캡처 패키지와 AI 모델은 설치하지 않는다. 서버에서는 OpenCV headless와 Qt 위젯 import만 검증하며 실제 Windows UI/WGC 동작은 별도 현장 검증 대상이다.
- 워크플로는 격리 작업 폴더의 `.test-site`에 의존성을 설치한 후 `python -m unittest discover -s tests -t . -v`를 수행한다. 테스트 실패 시 작업도 실패한다. 테스트 등록 자체는 실행을 의미하지 않는다.
