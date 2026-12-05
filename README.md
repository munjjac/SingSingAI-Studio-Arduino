# SingSingAI Studio · Arduino

Arduino Uno R3와 ESP32 등에서 사용할 스케치를 한국어·영어·중국어로 요청하고, 코드를 확인한 뒤 컴파일하거나 USB로 업로드하는 Windows 데스크톱 앱입니다. AI 연결에서는 로컬 모델, OpenAI, DeepSeek 또는 호환 API를 선택할 수 있습니다.

## Windows에서 시작하기

1. [GitHub Releases](https://github.com/munjjac/SingSingAI-Studio-Arduino/releases)에서 Windows x64용 `Setup.exe`를 받아 실행하세요. 첫 공개 버전은 서명되지 않은 프리뷰입니다.
2. 시작 메뉴의 **SingSingAI Studio (Arduino)** 를 엽니다. 첫 실행에는 인터넷 연결과 Microsoft Edge WebView2 Runtime이 필요합니다. 앱 전용 Python과 필요한 패키지가 준비되면 편집기가 열립니다. [Microsoft WebView2 다운로드](https://developer.microsoft.com/microsoft-edge/webview2/)
3. **보드 관리**에서 Uno R3용 Arduino AVR Boards 또는 ESP32용 패키지를 설치하고 상단에서 보드를 선택하세요.
4. 클라우드 AI를 쓰려면 **설정 → AI 연결**에서 본인의 제공사·모델·API 키를 입력하세요. 예를 들어 “LED 밝기가 서서히 변하는 PWM 스케치를 만들어줘”라고 요청한 뒤 컴파일할 수 있습니다. USB 업로드에는 해당 보드와 포트를 선택하세요.

로컬 AI를 사용하려면 호환 NVIDIA GPU와 드라이버가 필요합니다. 앱 설치 폴더에서 `.runtime\python\python.exe scripts\bootstrap_runtime.py --models small`을 실행하면 로컬 실행기와 소형 모델을 내려받습니다. 도구와 모델 다운로드에는 각각의 공급자 이용 조건이 적용됩니다. 사용자 프로젝트와 연결 설정은 Windows 사용자 프로필에 저장됩니다.

## 소스에서 실행

Windows x64와 Python 3.13, WebView2 환경에서 다음 명령을 실행하세요.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-ui.txt
.\.venv\Scripts\python.exe desktop.py --project .
```

Windows 온라인 설치본을 다시 빌드하려면 Inno Setup 6 이상과 Python을 준비한 뒤 `python packaging/github/build_release.py`를 실행하세요. 결과는 `dist/github` 아래에 생성됩니다.

## 개발 계획 및 라이선스

이 저장소에서는 Arduino 에디션을 개발합니다. 다음 에디션으로 MicroPython을 계획하고 있습니다.

Studio에서 직접 작성한 소스는 MIT 라이선스로 제공합니다. 아이콘의 저작권 및 라이선스는 [Bootstrap Icons 고지](web/icons/LICENSE.txt)에 있습니다. [Studio 라이선스](LICENSE) · [SingSingAI](https://singsingai.org)
