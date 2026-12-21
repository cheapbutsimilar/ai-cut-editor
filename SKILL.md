---
name: ai-cut-editor
description: "음악·대사 기반 가편집, 컷 시트 합의, Premiere XML 조립, 금지 프레임과 핸들 관리, 수동 편집 리싱크, ASS/SRT 자막 및 컷 경계 검수 보드. 애니 오프닝, MV, 드라마, 단편의 기존 영상 소스를 편집하거나 감독의 V1/V2 수정에 종속 트랙을 다시 맞출 때 사용한다."
---

# AI Cut Editor

원본을 그대로 연결하고 합의한 컷만 새 시퀀스로 조립한다. 경로는 이 스킬 디렉터리를 기준으로 해석한다. Python 3.10+, FFmpeg·FFprobe, [Python 패키지](scripts/requirements.txt)가 필요하다. 기존 프로젝트, 잠금 파일, 실행 중인 편집 앱은 건드리지 않는다.

## 시작

스킬 폴더에서 아래 명령을 사용한다. `PROJECT`는 실제 폴더 경로로 바꾼다. 기본 명령은 초안까지만 만든다.

```powershell
python scripts/ai_cut_editor.py --project-dir "PROJECT"
# ai-cut/cut_sheet.csv와 audio_sheet.csv를 검토하고 편집 방향을 합의한 뒤
python scripts/ai_cut_editor.py build --project-dir "PROJECT" --approve
```

입력 형식, 사용 예시, 버전 관리와 재동기화 조건은 [입출력 규약](references/formats.md)을 읽는다. 경로, 프로젝트명, 컷 번호, 프레임레이트를 과거 작업에서 가져오지 않는다.

## 0. 인제스트와 제외 범위

- 촬영본, 사운드 마스터, SFX, 이전 출력물을 구별한다. 필요하면 `--sources`로 원본 폴더만 고른다. 프레임은 0부터, OUT은 제외한다. 원본 프레임과 시퀀스 프레임을 구분한다.
- 클립 양끝을 기본 0.2초씩 제외한다. 감독이 버린 구도나 모핑은 **원본** 기준으로 찾아 프로젝트 루트의 `exclude_ranges.json`에 기록한다. 정확한 문제 구간만 제외하고, 전체 테이크를 버리라는 지시는 전체 구간으로 기록한다.
- 원본 핸들과 안전하게 쓸 수 있는 핸들은 다르다. 편집 화면에서 늘릴 수 있어도 금지 구간을 침범하면 재동기화에 실패한다. 소스가 모자라면 짧아진 길이와 필요한 추가 촬영분을 알린다.

## 1. 시간 설계와 컷 시트 합의

- `--mode music`은 RMS 변화와 비트 피크로 큰 구간을 잡고 리듬을 나눈 뒤 강세에 짧은 인서트를 제안한다. 동작량은 진입점 후보에만 쓴다. 실제 원본의 시선, 움직임 방향, 반복 구도, 가사와 장면의 관계를 보고 소스와 IN/OUT을 다듬는다.
- `--mode dialogue`는 먼저 대사와 핵심 효과음을 듣고 마커를 잡는다. 대사가 시작되는 프레임을 기준으로 J컷은 소리가 먼저, L컷은 화면이 먼저 오도록 0.3~0.5초 어긋나게 한다. 3~4초 홀드, 0.4초 연타, 1초 정적은 대사보다 우선하지 않는다. 마커가 없을 때의 음량 기반 추정은 발화 인식이 아니다.
- `ai-cut/analysis.json`과 `audio_sheet.csv`에서 강세, 대사 연속성, 남는 소리 핸들을 확인한다. 감독이 지킨 장면, 금지 구간, 시작·마지막 샷을 실제 프레임과 대조한다. `cut_sheet.csv`에서 민감한 경계 몇 곳을 타임코드와 이유로 요약하고 승인을 받는다.
- **사용자가 현재 컷 시트에 동의하기 전에는 build를 실행하지 않는다.** 초안 단계에서 MP4를 렌더하지 않는다. 기존 승인본을 대상으로 요청받은 수동 리싱크는 아래 3단계를 사용한다.

## 2. 전환과 텍스트

동작을 잇는 하드 컷이 기본이다. 먼저 IN/OUT, 시선 방향, 다른 테이크로 해결한다. 경계의 80% 이상은 하드 컷으로 유지한다. 화면을 겹치지 않는다. 예외로 필요한 곳만 들어오는 행의 `transition`을 `dip`으로 바꿔 4프레임 동안 검정 14%를 얹는다. 얼굴 이중 노출이나 전체 백색 플래시로 연결을 숨기지 않는다.

대사·가사와 타이틀은 `markers.csv`에 기록한다. V6 XML Text와 편집용 ASS·SRT를 제공한다. ASS 외곽선은 3이고 자막을 대사 끝보다 0.1초 먼저 내린다. Premiere가 Text를 생략하면 SRT를 캡션 트랙으로 가져온다. 이때 중복으로 보이는 V6은 끈다. 자막을 투명 영상으로 굽지 않는다.

## 3. Premiere 조립과 감독 수정

`build --approve`는 `ai-cut/vNNN/timeline.xml`과 검수 자료를 만든다. 원본과 새 버전의 PNG를 함께 유지한다. 표준 트랙은 V1/V2 원본, V3 컷별 DI, V4 전체 DI, V5 타이틀·효과, V6 자막, A1 음악·대사, A2 효과음, A3 예비, A4 음소거 원음이다.

XML의 V3/V4는 투명 PNG로 길이를 잡는다. 실제 조정 레이어가 필요하면 XML을 가져와 저장한 Premiere 프로젝트에서 `activate-di`를 사용하고, 새 사본의 조정 레이어를 확인한 뒤 Lumetri를 적용한다. XML로 네이티브 효과까지 복원된다고 가정하지 않는다.

```powershell
python scripts/ai_cut_editor.py activate-di --project-dir "PROJECT" --prproj "import.prproj"
python scripts/ai_cut_editor.py sync-manual --project-dir "PROJECT" --base v001 --xml "director.xml"
```

감독이 편집한 **시퀀스 한 개**를 Premiere에서 Final Cut Pro XML로 내보낸 파일을 사용한다. 기준 버전을 확인하고 `sync_report.json`에서 이동량, V3·V5·V6·A4, 마지막 프레임, 자막 종료 여백을 검토한다. 추가·삭제·재배열, 속도 변경, 매칭 불확실성은 강제로 맞추지 않는다. 변경된 구성으로 컷 시트를 다시 잡는다.

## 4. 검수와 인계

`06_Overview.jpg` 32장으로 흐름을 보고 `07_Details*.jpg` 모든 페이지에서 각 경계의 −2, −1, 0, +1 프레임을 확인한다. 밝기 경고는 검수 후보로 취급한다. 의심되는 곳은 앞뒤 1~2초를 소리와 함께 확인한다.

기본 보드는 원본 프레임 기준이다. 출력본이 있으면 아래 명령으로 실제 DI·그래픽·자막까지 다시 본다.

```powershell
python scripts/ai_cut_editor.py boards --project-dir "PROJECT" --base v002 --preview "master.mp4"
```

완료 시 채택 버전, 길이와 컷 수, XML·자막·보드 경로, 직접 검증한 범위와 실제 Premiere에서 남은 확인 사항을 전한다.
