# 입출력 규약

## 프로젝트와 의존성

Python 3.10 이상, PATH에 있는 ffmpeg와 ffprobe, NumPy, Pillow를 사용한다. Python 모듈이 없을 때만 스킬 폴더에서 `python -m pip install -r scripts/requirements.txt`를 실행한다. 네트워크 서비스나 Adobe 앱은 CLI 실행에 필요하지 않다.

`--project-dir` 아래의 원본을 재귀 검색한다. 숨김 폴더와 자체 출력 `ai-cut/`은 건너뛴다. 이전 결과물과 프록시가 섞였으면 `--sources rushes`처럼 범위를 지정한다. 모든 소스 경로는 프로젝트 루트 기준이며 한글·공백을 지원한다. 별도 음원이 하나면 음악, 없으면 대사로 추정한다. SFX나 대사 소스로 지정한 파일은 자동 마스터 후보에서 빠진다. 여러 후보 중에는 `--audio`로 고른다.

```powershell
python scripts/ai_cut_editor.py plan --project-dir "PROJECT" --sources rushes --mode music --audio "audio/song.wav" --fps 24000/1001 --size 1920x1080 --duration 89.5
python scripts/ai_cut_editor.py plan --project-dir "PROJECT" --mode dialogue --audio "radio.wav"
python scripts/ai_cut_editor.py plan --project-dir "PROJECT" --mode dialogue --audio none --trim 0.2
```

각 명령은 별도의 예다. 이미 초안이 있으면 이전 옵션을 포함해 `--replan`으로 다시 실행한다. 기존 초안 4개 파일은 `draftNNN/`에 보관되고 승인 버전은 유지된다. 원본 파일과 최종 마스터를 섞지 않는다.

- 프레임레이트와 해상도 기본값은 자연 정렬 첫 영상에서 얻는다. 정수 CFR 및 23.976·29.97·59.94 등 1000/1001 계열을 지원한다. VFR 의심 소스는 먼저 CFR로 변환하고 제외 범위를 변환본 기준으로 재확인한다. 소스의 첫 프레임이 0이며 원래 카메라의 시작 타임코드는 적용하지 않는다.
- `--duration`은 초 단위다. 생략하면 마스터 길이, 마스터가 없으면 마지막 마커 OUT, 마커도 없으면 사용 가능한 전체 분량을 기준으로 잡는다. 부족한 화면을 자동 반복하지 않는다. 여러 FPS가 섞이면 원본 프레임 반올림으로 길이가 더 짧아질 수 있다.
- mono/stereo, 첫 번째 영상과 오디오 스트림 기준이다. 멀티캠·다중 언어 트랙은 먼저 사용할 스트림과 싱크를 정한다. 외부 대사 마스터는 `--mode dialogue`를 명시한다.

## 선택 입력 1 · exclude_ranges.json

프로젝트 루트에 UTF-8 JSON 객체로 저장한다. 키는 동일한 파일명이 여럿이어도 유일하도록 프로젝트 기준 경로를 쓴다. 각 쌍은 **원본 프레임** [IN, OUT)이다. 전체 120프레임을 제외하는 예도 포함했다.

```json
{
  "rushes/a.mp4": [[15, 24], [61, 68]],
  "rushes/b.mov": [[0, 120]]
}
```

기본 트림은 양쪽 각각 0.2초를 원본 FPS에서 가장 가까운 정수 프레임으로 계산한다. 24p에서 5f, 30p에서 6f다. 모르는 파일과 잘못된 범위는 오류다. 승인·리싱크 시 계획 당시와 현재 모두 안전한 구간만 허용한다. 금지를 의도적으로 해제할 때는 재계획한다. Premiere의 수동 드래그 자체를 막는 플러그인은 아니므로 내보낸 XML을 반드시 재검사한다.

## 선택 입력 2 · markers.csv

프로젝트 루트에 UTF-8 CSV로 저장한다. 최소 열은 `start,end,kind,text`다. 시작과 종료는 **시퀀스 프레임** [IN, OUT)이며, 자막 종료 보정 전의 실제 발화 종료를 쓴다. 쉼표를 포함한 문구는 따옴표로 감싼다.

```csv
start,end,kind,text,source,src_in
0,48,title,첫날,,
12,72,dialogue,지금 가자.,,
79,91,sfx,문 닫힘,audio/door.wav,0
96,120,silence,,,
120,168,dialogue,들려?,rushes/a.mp4,12
180,204,subtitle,멀리서 들리는 음악,,
204,205,beat,,,
216,288,hold,,,
```

| kind | 동작 |
|---|---|
| dialogue | 발화 마커와 V6 문구다. text가 비면 타이밍만 반영한다. 독립 마스터가 없으면 source와 src_in으로 한 문장 전체를 지정할 수 있다. |
| sfx | 강세를 잡고 시퀀스 마커를 만든다. 별도 오디오 source를 주면 A2에 실제 음원을 배치한다. |
| hold / silence | 화면을 유지할 구간이다. silence는 별도 마스터가 없는 A1의 해당 구간을 비운다. 외부 마스터는 원본 재생을 유지한다. |
| beat | 수동 강세를 지정한다. end 생략 시 한 프레임이다. |
| title / subtitle | 각각 V5와 V6 텍스트다. 타이밍 분석에 강세로 넣지 않는다. 같은 레이어끼리 겹치지 않게 한다. |

동영상의 `src_in`은 원본 프레임, 별도 음원의 `src_in`은 시퀀스 FPS 환산 프레임이다. 핀을 지정할 때 영상의 트림·금지 구간도 지킨다. 별도 대사 마스터와 개별 대사 핀을 섞지 않는다. 하나의 A1에 겹치는 대사가 있다면 사전 믹스된 라디오 마스터를 쓴다. 행에 소스가 없으면 테이크가 바뀌는 대사 구간을 한 테이크로 제안한다. 제안이 실제 대사 내용과 맞는지는 소리로 확인한다. 음원이 없으면 텍스트로 목소리를 만들지 않는다.

## 편집 가능한 초안

| 경로 | 기준 |
|---|---|
| ai-cut/cut_sheet.csv | 승인 대상이다. 행 순서가 화면 순서이며 각 행은 한 컷이다. |
| ai-cut/audio_sheet.csv | A1의 제안과 실제 소스 범위를 확인하는 보고서다. 수정은 마커나 컷 시트에서 한다. |
| ai-cut/plan.json | 미디어 속성, 크기·수정 시각, 안전한 창, 마커와 경고를 보관한다. |
| ai-cut/analysis.json | 10ms RMS, 비트와 패스별 편집점, 오디오 경계의 근거를 기록한다. |

- `id`는 C 뒤에 숫자를 붙인 고유값이다. `track`은 1 또는 2, `source`는 계획에 포함된 원본 상대 경로다.
- `start,end`는 시퀀스 프레임이다. 첫 시작은 0, 이웃 행의 OUT과 IN은 같아야 한다. `src_in,src_out`은 한 안전 구간 안의 원본 프레임이다. 원본 길이는 `ceil((end-start) × 원본 FPS / 시퀀스 FPS)`다. 전체 길이를 바꾸면 재계획한다.
- `offset`은 해당 행 시작에서 오디오 경계까지의 부호 있는 시퀀스 프레임 수다. 24p에서 −10은 J, +10은 L이다. 별도 마스터에서는 화면 경계만 상대적으로 어긋나며 소리는 원래 시각 그대로 이어진다. 마스터가 없는 대사 핀과 연속성 보정이 우선한다. 실제 결과는 버전별 audio_sheet.csv를 확인한다.
- `transition`은 cut 또는 dip이다. 첫 행은 cut이다. dip은 양쪽이 각각 6f 이상일 때만 허용하고 V5 타이틀과 겹치지 않게 한다. `reason`에는 선택 이유를 적는다.
- `safe_head,safe_tail,src_fps,tc_in,tc_out`은 파생값이다. tc는 NDF 시퀀스 타임코드다. CSV 편집 뒤 build가 다시 계산한다. 안전 핸들은 금지 구간까지 남은 거리이며, 다른 컷에 쓰인 장면과 중복될 수 있다.

## 승인본과 수동 편집

`build --approve`와 `sync-manual`은 항상 새 `vNNN/`을 사용한다. `manifest.json`이 생성된 버전만 완료본이다. XML은 원본의 로컬 절대 URI를 참조한다. 이동할 때는 원본과 레이어 PNG를 함께 옮기고 다시 연결한다.

1. Premiere에서 `timeline.xml`을 가져온다. FCP 7 xmeml의 Text 변환은 Premiere 버전에 따라 다르다. 가사는 ASS 또는 SRT로 대체할 수 있다. 타이틀 원문과 시각은 markers.csv에 남는다.
2. 네이티브 DI가 필요하면 가져온 직후 저장한 프로젝트를 `activate-di --prproj`로 지정한다. 지원하는 gzip XML 그래프에서 V3/V4 전용 투명 PNG를 확인한 뒤 마스터 플래그만 켠 `*.adjustments.prproj` 사본을 만든다. 기존 파일을 덮어쓰지 않는다. 지원되지 않는 Premiere 버전이면 V3·V4의 길이에 맞춰 앱에서 조정 레이어를 만든다. Lumetri 값이나 룩을 임의로 넣지 않는다.
3. 감독 수정 뒤 해당 시퀀스만 **Final Cut Pro XML**로 내보낸다. `sync-manual --base v001 --xml director.xml`로 비교한다. `--base` 생략 시 마지막 완료 버전이 기준이다. 기준 버전의 원본 경로, 컷 순서, 트랙 구조를 유지한다. XML에 없는 플러그인 효과나 Premiere 전용 메타데이터는 전송되지 않는다.
4. V3와 A4는 새 샷 범위를 따르고 V4는 전체 길이를 따른다. V5 효과는 편집점 중심을 지킨다. V5 타이틀과 V6의 시작·종료는 경계에 있으면 그대로 따라가고, 0.5초 이내면 가까운 경계와의 간격을 보존한다. 그 외는 컷 시작과의 간격을 유지한다. A2와 라디오 마커는 절대 시각을 지킨다. 대사 리싱크 후에는 자막과 음성의 차이를 다시 듣는다.
5. 자막 문구를 별도로 고쳤다면 `--captions corrected.ass` 또는 `--captions corrected.srt`를 sync-manual에 추가한다. 같은 개수·순서의 평문만 적용한다. ASS의 Name 열 ID를 유지한다. 스타일과 타이밍은 표준값으로 재계산한다.
6. 프레임 공백·겹침, 다른 테이크, 알 수 없는 트랙 구조, 시간 재매핑, 추가 전환, 범위 밖 키프레임은 자동 추측하지 않는다. 변경한 부분을 확인하고 시트부터 새 버전으로 분기한다. XML을 가져온 뒤 실제 앱에서 오디오 채널·조정 레이어·자막·키프레임과 종료 프레임을 확인한다.

## 검수 자료

원본 모드에서는 각 샘플을 직접 디코딩한다. `board_index.json`의 F는 시퀀스 프레임, S는 대응 원본 프레임이다. 출력본 모드는 Premiere 렌더의 FPS와 프레임 수가 동일해야 한다. 최종 영상과 버전이 같은지도 확인한다. Details는 페이지당 8경계다. WHITE·BLACK은 밝기 극단 픽셀이 95% 이상인 샘플, LUMA JUMP는 경계 양쪽 평균 밝기가 64/255 이상 차이 나는 경우다. 원본 플래시와 편집 효과를 구분한다.

회귀 테스트는 스킬 폴더에서 `python -B -m unittest discover -s tests -v`로 실행한다. 합성 영상과 임시 프로젝트를 사용하며 Premiere를 실행하지 않는다.
