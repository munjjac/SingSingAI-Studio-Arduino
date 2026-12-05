"use strict";

// Local Arduino editing assistance. No model requests or compiler process required.
(() => {
  const types = new Set("void bool boolean byte word char int float double unsigned signed long short const constexpr static volatile extern inline auto typedef struct enum union class public private protected virtual template typename uint8_t uint16_t uint32_t uint64_t int8_t int16_t int32_t int64_t size_t String PROGMEM".split(" "));
  const keywords = new Set("if else for while do switch case default break continue return goto sizeof new delete namespace using try catch throw".split(" "));
  const constants = "HIGH LOW INPUT OUTPUT INPUT_PULLUP LED_BUILTIN true false nullptr NULL PI HALF_PI TWO_PI DEG_TO_RAD RAD_TO_DEG DEC HEX OCT BIN LSBFIRST MSBFIRST CHANGE RISING FALLING DEFAULT EXTERNAL".split(" ");
  const fn = (name, args, description) => ({name, kind:"함수", signature:`${name}(${args})`, description, callable:true});
  const functions = [
    fn("setup", "", "전원을 켜거나 리셋한 뒤 한 번 실행"), fn("loop", "", "반복 실행할 동작"),
    fn("pinMode", "pin, mode", "핀을 INPUT, OUTPUT 또는 INPUT_PULLUP으로 설정"),
    fn("digitalWrite", "pin, value", "디지털 핀에 HIGH 또는 LOW 출력"), fn("digitalRead", "pin", "디지털 핀의 HIGH 또는 LOW 읽기"),
    fn("analogRead", "pin", "아날로그 입력값 읽기"), fn("analogWrite", "pin, value", "지원되는 PWM 핀의 출력값 설정"),
    fn("analogReference", "type", "보드가 지원하는 아날로그 기준 전압 선택"),
    fn("delay", "ms", "밀리초 단위 대기"), fn("delayMicroseconds", "us", "마이크로초 단위 대기"),
    fn("millis", "", "시작 후 경과한 밀리초 반환"), fn("micros", "", "시작 후 경과한 마이크로초 반환"),
    fn("tone", "pin, frequency, duration", "지정한 주파수 출력 · duration 생략 가능"), fn("noTone", "pin", "주파수 출력 중지"),
    fn("pulseIn", "pin, value, timeout", "펄스 길이 측정 · timeout 생략 가능"),
    fn("shiftOut", "dataPin, clockPin, bitOrder, value", "비트를 순서대로 출력"), fn("shiftIn", "dataPin, clockPin, bitOrder", "비트를 순서대로 읽기"),
    fn("attachInterrupt", "interrupt, ISR, mode", "인터럽트 처리 함수 등록"), fn("detachInterrupt", "interrupt", "인터럽트 해제"),
    fn("digitalPinToInterrupt", "pin", "보드의 핀을 인터럽트 번호로 변환"), fn("interrupts", "", "인터럽트 허용"), fn("noInterrupts", "", "인터럽트 일시 중지"),
    fn("map", "value, fromLow, fromHigh, toLow, toHigh", "값을 다른 범위로 변환"), fn("constrain", "value, low, high", "값을 범위 안으로 제한"),
    fn("min", "a, b", "작은 값 반환"), fn("max", "a, b", "큰 값 반환"), fn("abs", "value", "절댓값 반환"),
    fn("random", "min, max", "난수 반환 · min 생략 가능"), fn("randomSeed", "seed", "난수 시드 설정"),
    ...["sqrt", "sq", "sin", "cos", "tan"].map(name => fn(name, "value", "수학 함수")),
    ...["bitRead", "bitSet", "bitClear"].map(name => fn(name, "value, bit", "지정한 비트 읽기 또는 변경")),
    fn("bitWrite", "value, bit, bitvalue", "지정한 비트에 값 쓰기"), fn("bit", "n", "비트 마스크 반환"),
    fn("lowByte", "value", "하위 바이트 반환"), fn("highByte", "value", "상위 바이트 반환"), fn("F", "text", "문자열 리터럴을 플래시 메모리에 보관")
  ];
  const serial = [fn("begin", "baud", "시리얼 통신 속도 설정"), fn("end", "", "시리얼 통신 종료"), fn("print", "value", "값 출력"), fn("println", "value", "값 출력 후 줄바꿈"), fn("available", "", "읽을 수 있는 바이트 수"), fn("read", "", "수신 바이트 읽기"), fn("peek", "", "다음 바이트 확인"), fn("write", "data", "바이트 전송"), fn("flush", "", "송신 완료 대기"), fn("readString", "", "문자열 읽기"), fn("readStringUntil", "terminator", "종료 문자까지 읽기"), fn("parseInt", "", "정수 읽기"), fn("parseFloat", "", "실수 읽기"), fn("setTimeout", "ms", "읽기 대기 시간 설정"), fn("readBytes", "buffer, length", "수신 데이터를 버퍼에 읽기")];
  const members = {
    Serial:serial,
    Wire:[fn("begin", "", "I2C 시작"), fn("setClock", "frequency", "I2C 통신 속도 설정"), fn("beginTransmission", "address", "I2C 송신 시작"), fn("endTransmission", "", "I2C 송신 완료"), fn("requestFrom", "address, quantity", "I2C 데이터 수신 요청"), fn("available", "", "수신 바이트 수"), fn("read", "", "I2C 바이트 읽기"), fn("write", "data", "I2C 데이터 쓰기")],
    SPI:[fn("begin", "", "SPI 시작"), fn("end", "", "SPI 종료"), fn("beginTransaction", "settings", "SPI 통신 설정 적용"), fn("endTransaction", "", "SPI 통신 종료"), fn("transfer", "data", "SPI 바이트 송수신"), fn("transfer16", "data", "SPI 16비트 송수신")],
    EEPROM:[fn("read", "address", "EEPROM 바이트 읽기"), fn("write", "address, value", "EEPROM 바이트 쓰기"), fn("update", "address, value", "값이 달라졌을 때만 쓰기"), fn("get", "address, data", "저장된 값 읽기"), fn("put", "address, data", "값 저장"), fn("length", "", "EEPROM 크기")],
    Servo:[fn("attach", "pin", "서보 연결"), fn("detach", "", "서보 해제"), fn("write", "angle", "서보 각도 설정"), fn("writeMicroseconds", "us", "서보 펄스 폭 설정"), fn("read", "", "마지막 설정 각도"), fn("attached", "", "서보 연결 여부")],
    String:[fn("length", "", "문자열 길이"), fn("charAt", "index", "지정 위치의 문자"), fn("substring", "from, to", "부분 문자열 · to 생략 가능"), fn("indexOf", "value", "문자 또는 문자열 위치"), fn("startsWith", "prefix", "접두어 확인"), fn("endsWith", "suffix", "접미어 확인"), fn("equals", "value", "문자열 비교"), fn("toInt", "", "정수로 변환"), fn("toFloat", "", "실수로 변환"), fn("trim", "", "앞뒤 공백 제거"), fn("c_str", "", "C 문자열 포인터"), fn("replace", "find, replacement", "문자열 치환")]
  };
  const escape = text => text.replace(/[&<>"']/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));
  function tokens(source) {
    const regex = /\/\/[^\n]*|\/\*[\s\S]*?(?:\*\/|$)|(?:u8|u|U|L)?R"([^\s()\\]{0,16})\([\s\S]*?(?:\)\1"|$)|"(?:\\[\s\S]|[^"\\])*(?:"|$)|'(?:\\[\s\S]|[^'\\\n])*(?:'|$)|#[ \t]*[A-Za-z_]\w*|\b(?:0[xX][\da-fA-F]+|0[bB][01]+|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)[uUlLfF]*\b|\b[A-Za-z_]\w*\b/g;
    return [...source.matchAll(regex)].map(match => {
      const text=match[0], start=match.index, end=start+text.length;
      const type = text.startsWith("//") || text.startsWith("/*") ? "comment" : /^(?:"|'|(?:u8|u|U|L)?R")/.test(text) ? "string" : text.startsWith("#") ? "directive" : /^\d/.test(text) ? "number" : types.has(text) ? "type" : keywords.has(text) ? "keyword" : constants.includes(text) || /^[A-Z][A-Z0-9_]+$/.test(text) ? "constant" : /^\s*\(/.test(source.slice(end)) ? "function" : "plain";
      return {text,start,end,type};
    });
  }
  function highlight(source) {
    let result="", end=0;
    for (const token of tokens(source)) {
      result += escape(source.slice(end,token.start));
      result += token.type === "plain" ? escape(token.text) : `<span class="syntax-${token.type}">${escape(token.text)}</span>`;
      end=token.end;
    }
    return result + escape(source.slice(end)) + "\n";
  }
  const cppPath = path => /\.(ino|c|cpp|h|hpp)$/i.test(path || "sketch.ino");
  function codeOnly(source, markLiterals=false, lexical=tokens(source)) {
    let result=source.split("");
    for (const t of lexical) if (["comment","string"].includes(t.type)) {
      for(let i=t.start;i<t.end;i++) if(result[i]!=="\n") result[i]=" ";
      if(markLiterals && t.type==="string") result[t.start]="x";
    }
    return result.join("");
  }
  const indentUnit = "  ";
  const lineStart = (source, index) => index ? source.lastIndexOf("\n", index - 1) + 1 : 0;
  const leading = text => text.match(/^[ \t]*/)[0];
  const nextIndent = prefix => /^\t+$/.test(prefix) ? "\t" : indentUnit;
  function openerIndent(source, clean, closer) {
    const opener = { "}":"{", ")":"(", "]":"[" }[closer];
    let depth = 0;
    for (let n = clean.length - 1; n >= 0; n--) {
      if (clean[n] === closer) depth++;
      if (clean[n] === opener) {
        if (depth === 0) return leading(source.slice(lineStart(source, n), n));
        depth--;
      }
    }
    return null;
  }
  function newlineEdit(source, start, end, path) {
    const from = lineStart(source, start);
    const left = source.slice(from, start);
    const base = leading(left);
    let text = "\n" + base, caret = start + text.length;
    if (cppPath(path)) {
      const before = source.slice(0, start), lexical = tokens(before);
      const literal = lexical.at(-1);
      const raw = literal?.type === "string" && /^(?:u8|u|U|L)?R"([^\s()\\]{0,16})\(/.exec(literal.text);
      if (raw && literal.end === start && !literal.text.endsWith(")" + raw[1] + '"')) {
        return {start, end, text:"\n", caret:start + 1};
      }
      const clean = codeOnly(before, true, lexical);
      const line = clean.slice(from).trimEnd();
      const opener = line.slice(-1);
      const expected = { "{":"}", "(":")", "[":"]" }[opener];
      const right = source.slice(end);
      const padding = leading(right);
      const closer = right[padding.length];
      if (expected || /^\s*(?:case\b.*|default)\s*:$/.test(line)) {
        text += nextIndent(base);
        caret = start + text.length;
        end += padding.length;
        if (expected && closer === expected) text += "\n" + base;
      } else if (["}", ")", "]"].includes(closer) && codeOnly(source.slice(0,start) + closer).endsWith(closer)) {
        const match = openerIndent(source, clean, closer);
        if (match !== null) {
          end += padding.length;
          text = "\n" + match;
          caret = start + text.length;
        }
      }
    }
    return {start, end, text, caret};
  }
  function closingEdit(source, start, end, closer) {
    const from = lineStart(source, start);
    const prefix = source.slice(from, start);
    if (!/^[ \t]*$/.test(prefix)) return null;
    const clean = codeOnly(source.slice(0,start) + closer);
    if (!clean.endsWith(closer)) return null;
    const indent = openerIndent(source, clean.slice(0,-1), closer);
    if (indent === null || indent === prefix) return null;
    return { start:from, end, text:indent + closer };
  }
  function tabEdit(source, start, end, outdent) {
    const from = lineStart(source, start);
    if (!outdent && start === end) {
      const column = source.slice(from,start).split("").reduce((col, ch) => col + (ch === "\t" ? 2 - col % 2 : 1), 0);
      return {start, end, text:" ".repeat(2 - column % 2)};
    }
    // A selection ending at the start of a line does not cover that line.
    const last = end > start && source[end - 1] === "\n" ? end - 1 : end;
    const eol = source.indexOf("\n", last);
    const to = eol < 0 ? source.length : eol;
    const lines = source.slice(from,to).split("\n");
    let firstDelta = 0, totalDelta = 0, lastDelta = 0;
    const replacement = lines.map((line, i) => {
      const changed = outdent ? line.replace(/^(?:\t| {1,2})/, "") : nextIndent(leading(line)) + line;
      lastDelta = changed.length - line.length;
      if (!i) firstDelta = lastDelta;
      totalDelta += lastDelta;
      return changed;
    }).join("\n");
    const first = Math.max(from, start + firstDelta);
    const lastStart = lineStart(source, last) + totalDelta - lastDelta;
    return {start:from, end:to, text:replacement, caret:first, anchorEnd:Math.max(lastStart, end + totalDelta)};
  }
  function complete(source, caret, context={}, force=false) {
    if (!cppPath(context.path)) return null;
    const before=source.slice(0,caret), line=before.slice(before.lastIndexOf("\n")+1);
    const include=/^\s*#\s*include\s*([<"])([^>"]*)$/.exec(line);
    const lexical=tokens(source).find(t=>t.start<caret && (caret<t.end || caret===t.end && (t.text.startsWith("//") || t.text.startsWith("/*") && !t.text.endsWith("*/") || t.type==="string" && !/["']$/.test(t.text))));
    if (lexical?.type==="comment" || lexical?.type==="string" && !include) return null;
    let prefix=/[A-Za-z_]\w*$/.exec(before)?.[0] || "";
    let start=caret-prefix.length, end=caret+(source.slice(caret).match(/^\w*/)?.[0].length || 0), options=[];
    const sources=[source,...(context.sources || [])].slice(0,40);
    if (include) {
      prefix=include[2]; start=caret-prefix.length;
      end=caret+(source.slice(caret).match(/^[\w./-]*/)?.[0].length || 0);
      options=[...new Set(["Arduino.h","Wire.h","SPI.h","EEPROM.h",...(context.headers || [])])].map(name=>({name,kind:"헤더",description:"#include 헤더",closing:include[1]==="<"?">":'"'}));
    } else {
      const member=/([A-Za-z_]\w*)\s*(?:\.|->)\s*\w*$/.exec(before);
      if (!force && prefix.length<2 && !member) return null;
      if (member) {
        let type=member[1];
        if (/^Serial\d*$/.test(type)) type="Serial";
        if (!members[type]) {
          for (const code of sources) {
            const declaration=new RegExp(`\\b(Servo|String|HardwareSerial|SoftwareSerial)\\s*[*&]?\\s+${member[1]}\\b`).exec(codeOnly(code));
            if (declaration) {type=/Serial$/.test(declaration[1])?"Serial":declaration[1];break;}
          }
        }
        options=members[type] || [];
      } else {
        options=[...functions,...constants.map(name=>({name,kind:"상수",description:"Arduino 상수"})),...[...types,...keywords].map(name=>({name,kind:"키워드",description:"Arduino C++"})),{name:"Serial",kind:"객체",description:"시리얼 통신"}];
        for (const code of sources) {
          const clean=codeOnly(code);
          for (const match of clean.matchAll(/\b[A-Za-z_]\w{1,}\b/g)) {
            const name=match[0]; if (name===prefix && code===source && match.index===start) continue;
            options.push({name,kind:"스케치",description:"프로젝트 코드에서 사용한 이름",callable:/^\s*\(/.test(clean.slice(match.index+name.length))});
          }
          for(const name of ["Wire","SPI","EEPROM"]) if(new RegExp(`#\\s*include\\s*[<"]${name}\\.h[>"]`).test(code)) options.push({name,kind:"객체",description:`${name}.h`});
        }
        for(const symbol of context.symbols || []) if (/^[A-Za-z_]\w*$/.test(symbol.name)) options.push({name:symbol.name,kind:"스케치",signature:symbol.signature,description:symbol.path || "프로젝트 코드",callable:/function|method/.test(symbol.kind || "")});
      }
    }
    const seen=new Set();
    options=options.filter(item=>item.name.toLowerCase().startsWith(prefix.toLowerCase()) && !seen.has(item.name) && seen.add(item.name));
    options.sort((a,b)=>Number(b.name.startsWith(prefix))-Number(a.name.startsWith(prefix)) || a.name.localeCompare(b.name));
    return options.length ? {start,end,prefix,items:options.slice(0,60)} : null;
  }
  function insertion(source, result, item) {
    let text=item.name, offset=text.length;
    if (item.callable && !/^\s*\(/.test(source.slice(result.end))) {text+="()";offset=text.length-1;}
    if (item.closing && source[result.end]!==item.closing) {text+=item.closing;offset=text.length;}
    return {text,caret:result.start+offset};
  }
  function attach({editor,getContext}) {
    const popup=document.createElement("div"); popup.className="editor-completion"; popup.hidden=true;
    const list=document.createElement("div"); list.id="editor-completion-list"; list.setAttribute("role","listbox"); list.setAttribute("aria-label","코드 자동완성");
    const detail=document.createElement("div"); detail.className="completion-detail";
    const hint=document.createElement("div"); hint.className="completion-hint"; hint.textContent="↑↓ 선택 · Enter/Tab 적용 · Esc 닫기";
    popup.append(list,detail,hint); document.body.append(popup);
    editor.setAttribute("aria-autocomplete","list"); editor.setAttribute("aria-controls",list.id); editor.setAttribute("aria-expanded","false");
    const mirror=document.createElement("div"); mirror.className="completion-caret-mirror"; mirror.setAttribute("aria-hidden","true"); document.body.append(mirror);
    let result=null, selected=0, composing=false, enabled=true;
    try { enabled=localStorage.getItem("hardware-studio.autocomplete")!=="false"; } catch (_) {}
    const settings=document.querySelector('.settings-section');
    if(settings) {
      const label=document.createElement("label"); label.className="follow-control";
      const toggle=document.createElement("input"); toggle.id="editor-autocomplete-enabled"; toggle.type="checkbox"; toggle.checked=enabled;
      label.append(toggle,document.createTextNode("코드 자동완성 · Ctrl+Space로 직접 호출")); settings.append(label);
      toggle.addEventListener("change",()=>{enabled=toggle.checked;close();try{localStorage.setItem("hardware-studio.autocomplete",String(enabled));}catch(_){}});
    }
    function close(){popup.hidden=true;result=null;editor.setAttribute("aria-expanded","false");editor.removeAttribute("aria-activedescendant");}
    function position() {
      if(popup.hidden) return;
      const css=getComputedStyle(editor), rect=editor.getBoundingClientRect();
      for(const prop of ["fontFamily","fontSize","fontWeight","fontStyle","lineHeight","letterSpacing","tabSize","paddingTop","paddingLeft","paddingRight","paddingBottom","boxSizing"]) mirror.style[prop]=css[prop];
      mirror.style.width=`${editor.clientWidth}px`;
      mirror.textContent=editor.value.slice(0,editor.selectionStart);
      const marker=document.createElement("span"); marker.textContent="\u200b"; mirror.append(marker);
      const x=rect.left+marker.offsetLeft-editor.scrollLeft, y=rect.top+marker.offsetTop-editor.scrollTop;
      const lineHeight=parseFloat(css.lineHeight)||22;
      if(y<rect.top-1 || y>rect.bottom-lineHeight || x<rect.left-2 || x>rect.right){close();return;}
      const width=Math.min(410,window.innerWidth-16); popup.style.width=`${width}px`;
      popup.style.left=`${Math.max(8,Math.min(x,window.innerWidth-width-8))}px`;
      const below=window.innerHeight-y-lineHeight-8, above=y-8;
      const useBelow=below>=260 || below>=above;
      popup.style.maxHeight=`${Math.min(300,Math.max(120,useBelow?below:above))}px`;
      popup.style.top=`${useBelow?y+lineHeight:Math.max(8,y-popup.offsetHeight)}px`;
    }
    function select(index) {
      if(!result) return; selected=(index+result.items.length)%result.items.length;
      [...list.children].forEach((row,i)=>row.setAttribute("aria-selected",String(i===selected)));
      const row=list.children[selected], item=result.items[selected];
      editor.setAttribute("aria-activedescendant",row.id); row.scrollIntoView({block:"nearest"});
      detail.textContent=[item.signature || item.name,item.description].filter(Boolean).join("\n");
      position();
    }
    function show(force=false) {
      if(composing || editor.readOnly || editor.disabled || document.activeElement!==editor || editor.selectionStart!==editor.selectionEnd || !enabled&&!force){close();return;}
      result=complete(editor.value,editor.selectionStart,getContext(),force);
      if(!result){close();return;}
      list.replaceChildren();
      result.items.forEach((item,index)=>{
        const row=document.createElement("div"); row.id=`editor-completion-${index}`; row.setAttribute("role","option");
        const name=document.createElement("span"); name.textContent=item.name;
        const kind=document.createElement("small"); kind.textContent=item.kind; row.append(name,kind);
        row.addEventListener("pointerdown",event=>{event.preventDefault();selected=index;accept();});list.append(row);
      });
      popup.hidden=false; editor.setAttribute("aria-expanded","true"); selected=0; select(0);
    }
    function applyEdit(edit) {
      const direction = editor.selectionDirection;
      editor.setSelectionRange(edit.start,edit.end);
      // Native insertion joins the textarea's undo history and fires the usual draft update.
      const command = edit.text ? "insertText" : "delete";
      if(!document.execCommand(command,false,edit.text)) {
        editor.setRangeText(edit.text,edit.start,edit.end,"end");
        editor.dispatchEvent(new Event("input",{bubbles:true}));
      }
      const caret = edit.caret ?? edit.start + edit.text.length;
      editor.setSelectionRange(caret, edit.anchorEnd ?? caret, direction);
      close();
    }
    function accept() {
      if(!result || editor.readOnly || editor.disabled){close();return;}
      const edit=insertion(editor.value,result,result.items[selected]), start=result.start, end=result.end;
      editor.focus(); applyEdit({start,end,...edit});
    }
    editor.addEventListener("input",event=>{if(event.isComposing || event.inputType?.startsWith("history")){close();return;}show();});
    editor.addEventListener("compositionstart",()=>{composing=true;close();});
    editor.addEventListener("compositionend",()=>{composing=false;});
    editor.addEventListener("beforeinput", event => {
      if (!event.cancelable || composing || event.isComposing || editor.readOnly || editor.disabled) return;
      const {value, selectionStart:start, selectionEnd:end} = editor;
      let edit;
      if (event.inputType === "insertLineBreak" || event.inputType === "insertParagraph") {
        edit = newlineEdit(value, start, end, getContext().path);
        if (edit.text === "\n" && edit.end === end) return;
      } else if (event.inputType === "insertText" && ["}",")","]"].includes(event.data) && cppPath(getContext().path)) {
        edit = closingEdit(value, start, end, event.data);
      }
      if (edit) { event.preventDefault(); applyEdit(edit); }
    });
    editor.addEventListener("keydown",event=>{
      if(composing || event.isComposing || event.keyCode===229) return;
      if((event.ctrlKey||event.metaKey) && event.code==="Space") {event.preventDefault();event.stopImmediatePropagation();show(true);return;}
      if (event.key === "Tab" && (!result || event.shiftKey) && !event.ctrlKey && !event.metaKey && !event.altKey && !editor.readOnly && !editor.disabled) {
        event.preventDefault();
        const edit = tabEdit(editor.value, editor.selectionStart, editor.selectionEnd, event.shiftKey);
        if (edit.text !== editor.value.slice(edit.start, edit.end)) applyEdit(edit);
        close(); return;
      }
      if(!result) return;
      if(event.ctrlKey||event.metaKey||event.altKey){close();return;}
      if(["ArrowDown","ArrowUp","Enter","Tab","Escape"].includes(event.key) && !event.shiftKey) {
        if (event.key === "Enter") {
          const edit = insertion(editor.value, result, result.items[selected]);
          if (edit.text === editor.value.slice(result.start, result.end) && edit.caret === editor.selectionStart) {
            close(); return;
          }
        }
        event.preventDefault();event.stopImmediatePropagation();
        if(event.key==="Escape") close(); else if(event.key==="Enter"||event.key==="Tab") accept(); else select(selected+(event.key==="ArrowDown"?1:-1));
      } else if(["ArrowLeft","ArrowRight","Home","End","PageUp","PageDown","Tab","Enter"].includes(event.key)) close();
    },true);
    editor.addEventListener("blur",close);editor.addEventListener("pointerdown",close);editor.addEventListener("scroll",close);
    window.addEventListener("resize",close);document.addEventListener("pointerdown",event=>{if(event.target!==editor&&!popup.contains(event.target))close();});
    new MutationObserver(()=>{if(editor.readOnly||editor.disabled)close();}).observe(editor,{attributes:true,attributeFilter:["readonly","disabled"]});
    return {close};
  }
  const api={highlight,complete,insertion,newlineEdit,closingEdit,tabEdit,attach};
  if(typeof module!=="undefined" && module.exports) module.exports=api;
  if(typeof window!=="undefined") window.ArduinoEditor=api;
})();
