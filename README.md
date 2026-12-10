# 질문별 변경 기록 (prompt-diff)

Claude Code에 질문을 보내면 화면 오른쪽에 보기 창이 뜹니다. 왼쪽에는 이 세션의 질문이 질문마다 다른 형광펜 색으로,
오른쪽에는 그 질문 때 바뀐 파일이 뜨고, 각 질문이 바꾼 글자가 그 질문 색으로 칠해져 질문과 선으로 이어집니다.
기록은 이 PC 안에만 둡니다.

## 필요한 것

- Windows 10 또는 11
- Claude Code (데스크톱 앱의 Code 탭이나 터미널)
- 파이썬 3: 명령 프롬프트에서 `py -3 --version`을 쳐서 버전이 나오면 됩니다. 없으면 python.org에서 받아 깝니다.
  파이썬이 없으면 처음 한 번 안내가 뜨고, 그 뒤로는 기록하지 않습니다.
- Microsoft Edge(윈도우에 들어 있음, 없으면 Chrome): 보기 창을 띄웁니다.
- VS Code (없어도 됨): 파일 카드를 누르면 VS Code로 열립니다. 없으면 창 안에서 봅니다.

## 설치

설치한 뒤 Claude Code에서 **새 세션**을 열면 붙습니다(이미 열려 있던 세션에는 붙지 않음).
user 범위로 깔면 모든 폴더의 세션에서, project 범위면 그 폴더에서만 기록합니다.

- 데스크톱 앱만 쓴다면: 앱의 **+** → **Plugins**로는 새 마켓플레이스를 더할 수 없어서, 앱에 들어 있는 Claude Code
  (claude.exe)로 한 번 설치합니다(user 범위). Windows 키를 누르고 `powershell`을 쳐서 Windows PowerShell을 열고,
  아래 한 줄을 붙여 넣은 뒤 Enter를 누릅니다. `Successfully installed plugin: prompt-diff@prompt-diff`가 나오면 됩니다.

```powershell
$c = Get-ChildItem "$env:LOCALAPPDATA\Claude-Data\*\claude-code" -Recurse -Filter claude.exe -ErrorAction SilentlyContinue | Sort-Object LastWriteTime | Select-Object -Last 1; if ($c) { & $c.FullName plugin install prompt-diff --marketplace rlaxogk62-design/prompt-diff } else { 'claude.exe를 찾지 못했습니다 - 터미널용 Claude Code를 깔고 아래 명령 줄 방법을 쓰세요' }
```

- 터미널의 Claude Code 안: 아래 줄을 칩니다. 마켓플레이스를 더할지 물으면 `y`, 이어서 범위를 고릅니다.

```
/plugin install prompt-diff --marketplace rlaxogk62-design/prompt-diff
```

- 명령 줄(셸)에서 `claude` 명령이 잡히면:

```
claude plugin install prompt-diff --marketplace rlaxogk62-design/prompt-diff
```

## 쓰는 법

| 보이는 것·하는 것 | 뜻 |
|---|---|
| 질문 카드의 색 | 그 질문의 형광펜 색 (8가지를 차례로 돌려 씀) |
| 진한 칠 | 그 질문이 넣거나 바꾼 글자. 같은 곳을 여러 질문이 고쳤으면 마지막 질문 색 |
| 옅은 칠 | 그 질문이 새로 만든 파일 |
| 세로 막대 · 점선 카드 | 지운 자리 · 지운 파일 |
| 파일 카드의 +N −M | 이 세션에서 그 파일을 처음 기록한 모습 → 지금 모습의 차이 (더한 줄 · 지운 줄). 글이 아닌 파일이나 내용이 남지 않은 파일은 숫자를 보이지 않음 |
| 회색 칠 | 질문 밖에서 바뀐 곳 (다른 프로그램에서 고침, 창에서 직접 고침) |
| 칠한 곳에 마우스 | 어느 질문인지와 바뀌기 전 글 |
| 질문 누르기 | 그 질문의 칠과 선만 진하게 (다시 누르면 풀림) |
| 파일 누르기 | VS Code로 실제 파일이 열리고 처음 칠한 줄로 감 |
| 창에서 보기 → 고치기 | 이 창에서 파일 전체를 칠한 채로 보고, 그 자리에서 고쳐 저장(Ctrl+S) |

창을 닫으면 다음 질문을 보낼 때 다시 뜹니다. 창도 요청도 없이 30분이 지나면 보기 서버는 스스로 꺼집니다.

## 무엇을 어디에 기록하나

- 기록 폴더: `%USERPROFILE%\.claude\plugins\data\` 아래 `prompt-diff`로 시작하는 폴더. Claude Code가 플러그인마다
  주는 폴더라 플러그인을 업데이트해도 남습니다. 기록은 그 안의 `pdiff.db` 파일 하나입니다.
- 기록하는 것: 질문 글과 시각, 세션을 연 폴더 안에서 바뀐 글자 파일의 바뀌기 전·후 내용(압축해 둠), 지운 파일 목록.
- 내용 없이 바뀐 사실만 남기는 파일: 비밀 파일(.env, *.key 등), 글자가 아닌 파일(엑셀·그림), 1MB 넘는 파일.
- 지켜보지 않는 곳: 내려받기(Downloads) 폴더, OneDrive 폴더, 드라이브 맨 위, 사용자 폴더 전체, 기록 폴더.
  이런 곳에서 세션을 열면 기록하지 않습니다.
- 보기 서버는 127.0.0.1(이 PC 안)에서만 열리고, 기록은 밖으로 보내지 않습니다. 창도 이 PC에 있는 글꼴만 쓰고
  인터넷에 아무것도 요청하지 않습니다. 창은 Windows 설정과 상관없이 늘 어두운 바탕입니다.
- 창용 엣지 설정은 기록 폴더의 `window`에 따로 둡니다(평소 쓰는 엣지와 섞이지 않음). 이 폴더는 수백 MB까지 커질 수
  있습니다.
- 기록기 오류는 기록 폴더의 `hook-errors.log`에만 남습니다. 기록기는 언제나 종료 코드 0으로 끝나 질문이나 답을
  막지 않습니다.

## 설정 바꾸기

플러그인 폴더의 `config.json`을 기록 폴더로 복사해 고칩니다. 기록 폴더에 `config.json`이 있으면 그것을 읽습니다.

| 이름 | 뜻 | 기본값 |
|---|---|---|
| `watch` | 지켜볼 폴더 목록. `${project}`는 세션을 연 폴더 | `["${project}"]` |
| `block` | 지켜보지 않을 폴더 목록 | `[]` |
| `max_text_kb` | 내용까지 기록할 글자 파일의 크기 상한(KB) | `1024` |
| `port` | 보기 서버 포트 | `8786` |
| `window` | 질문을 보내면 보기 창을 띄울지 | `true` |

## 끄기·지우기

- 터미널: `claude plugin disable prompt-diff`(끄기), `claude plugin uninstall prompt-diff`(지우기).
  데스크톱 앱에서는 **+** → **Plugins** → **Manage plugins**에서 끄거나 지웁니다.
- 기록까지 지우려면 플러그인을 끈 뒤 기록 폴더를 지웁니다.

## 한계

- Windows에서만 됩니다 (보기 창과 VS Code 열기가 Windows 기능을 씀).
- 같은 폴더에서 세션 여러 개가 함께 일하면 다른 세션의 변경이 섞일 수 있습니다.
- 답을 중간에 멈추면 그 질문은 다음 질문을 보낼 때 '중간에 멈춤'으로 마감합니다.
- 파일 이름을 바꾸면 '지운 파일'과 '새 파일' 두 장으로 보입니다.
- VS Code에서 고쳐 저장한 것은 창에 바로 보이지 않고, 다음에 그 파일이 바뀔 때 회색(질문 밖)으로 보입니다.
- VS Code가 처음 보는 폴더는 '제한 모드'로 열리고, 한글에 노란 네모가 보일 수 있습니다. VS Code에서 그 폴더를
  믿음으로 두면 사라집니다.
- 8786번 포트를 다른 프로그램이 쓰고 있으면 창이 뜨지 않습니다. 기록 폴더의 `hook-errors.log`에 까닭이 남고,
  설정의 `port`를 바꾸면 됩니다.
