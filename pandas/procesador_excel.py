import os
import re
import time
from typing import Callable, Dict, Optional
import pandas as pd
from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from twocaptcha import TwoCaptcha


CONFIG = {
    "url": "https://numeracionyoperadores.cnmc.es/portabilidad/movil",
    "turnstile_sitekey": "0x4AAAAAACyCmd4tfWAwTefv",
    "max_intentos": 1,
    "timeout": 40,
    # Segundos máximos esperando a que aparezca la tarjeta con "Operador actual:" tras pulsar Buscar
    "espera_resultado": 50,
    # Pausa tras cargar la página y antes de pasar a la siguiente fila con internet lento
    "espera_red": 5,
    # Segundos extra para esperar si aparece el input de respuesta o la validación del widget
    "espera_verificacion": 12,
}

SELECTORES = {
    "input_numero": (By.CSS_SELECTOR, "input.v-field__input"),
    "btn_buscar": (
        By.XPATH,
        "//button[.//span[contains(normalize-space(), 'Buscar')] or contains(normalize-space(), 'Buscar')]",
    ),
    "tarjeta_resultado": (
        By.XPATH,
        "//div[contains(@class, 'v-card')][.//p[contains(normalize-space(), 'Operador actual:')]]",
    ),
}


def iniciar_driver() -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    driver = webdriver.Chrome(options=options)
    
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": """
            const origAttachShadow = Element.prototype.attachShadow;
            Element.prototype.attachShadow = function(options) {
                if (options && options.mode === 'closed') {
                    options.mode = 'open';
                }
                return origAttachShadow.call(this, options);
            };

            window._turnstileParams = null;
            const interval = setInterval(() => {
                if (window.turnstile && window.turnstile.render) {
                    const origRender = window.turnstile.render;
                    window.turnstile.render = function(container, params) {
                        window._turnstileParams = params || {};
                        return origRender.apply(this, arguments);
                    };
                    clearInterval(interval);
                }
            }, 50);
        """
    })
    
    driver.set_page_load_timeout(25)
    return driver

def escribir_numero(
    driver: webdriver.Chrome, wait: WebDriverWait, numero: str, log: Callable[[str], None]
) -> bool:
    try:
        campo = wait.until(EC.element_to_be_clickable(SELECTORES["input_numero"]))
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", campo)
        try:
            campo.click()
        except Exception:
            driver.execute_script("arguments[0].click();", campo)
            
        campo.send_keys(Keys.CONTROL, "a")
        campo.send_keys(Keys.BACKSPACE)
        campo.send_keys(str(numero))
        driver.execute_script(
            """
            arguments[0].dispatchEvent(new Event('input', { bubbles: true }));
            arguments[0].dispatchEvent(new Event('change', { bubbles: true }));
            """,
            campo,
        )
        log(f"  -> Número '{numero}' escrito en el campo.")
        return True
    except TimeoutException:
        log("  -> [ERROR] No se encontró el campo de número.")
        return False


def hacer_clic_buscar(driver: webdriver.Chrome, wait: WebDriverWait, log: Callable[[str], None]) -> None:
    boton = wait.until(EC.presence_of_element_located(SELECTORES["btn_buscar"]))
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", boton)

    fin = time.time() + 8
    while time.time() < fin:
        clases = boton.get_attribute("class") or ""
        deshabilitado = boton.get_attribute("disabled") is not None or "v-btn--disabled" in clases
        if not deshabilitado:
            break
        time.sleep(0.4)

    try:
        boton.click()
    except Exception:
        driver.execute_script("arguments[0].click();", boton)
    log("  -> Clic en 'Buscar'.")


def obtener_sitekey_turnstile(driver: webdriver.Chrome) -> Optional[str]:
    for el in driver.find_elements(By.CSS_SELECTOR, ".cf-turnstile, [data-sitekey]"):
        sk = (el.get_attribute("data-sitekey") or "").strip()
        if sk:
            return sk

    for frame in driver.find_elements(By.TAG_NAME, "iframe"):
        src = frame.get_attribute("src") or ""
        m = re.search(r"\b(0x4[a-zA-Z0-9_-]{10,})\b", src)
        if m:
            return m.group(1)

    sitekey_cfg = (CONFIG.get("turnstile_sitekey") or "").strip()
    return sitekey_cfg or None


def resolver_y_inyectar_turnstile(
    driver: webdriver.Chrome,
    api_key: str,
    sitekey: str,
    log: Callable[[str], None],
) -> bool:
    if not api_key or not api_key.strip():
        log("  -> [AVISO] Falta la API Key de 2Captcha.")
        return False

    # Esperar hasta 5 segundos a que Vue llame a turnstile.render y llene _turnstileParams
    ts_params = {}
    for _ in range(10):
        ts_params = driver.execute_script("return window._turnstileParams || {};") or {}
        if ts_params:
            break
        time.sleep(0.5)

    action = ts_params.get("action")
    cdata = ts_params.get("cData")
    pagedata = ts_params.get("chlPageData")

    solver = TwoCaptcha(api_key.strip())
    try:
        log(f"  -> Solicitando token Turnstile a 2Captcha (sitekey={sitekey}, action={action}, cdata={bool(cdata)})...")
        kwargs = {"sitekey": sitekey, "url": driver.current_url}
        if action:
            kwargs["action"] = action
        if cdata:
            kwargs["data"] = cdata
        if pagedata:
            kwargs["pagedata"] = pagedata

        respuesta = solver.turnstile(**kwargs)
        token = respuesta.get("code") if isinstance(respuesta, dict) else str(respuesta)
        token = (token or "").strip()
        if not token:
            log("  -> [AVISO] 2Captcha devolvió un token vacío.")
            return False
    except Exception as exc:
        log(f"  -> [ERROR 2Captcha] {type(exc).__name__}: {repr(exc)}")
        return False

    log(f"  -> Token recibido de 2Captcha (longitud={len(token)}).")

    script_inyectar = """
        const token = arguments[0];
        let total = 0;
        let callbackEjecutado = false;

        function rellenarEnTodoElDOM(raiz) {
            try {
                const campos = raiz.querySelectorAll(
                    'input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"], [name="cf-turnstile-response"]'
                );
                campos.forEach((inp) => {
                    inp.value = token;
                    inp.dispatchEvent(new Event('input', { bubbles: true }));
                    inp.dispatchEvent(new Event('change', { bubbles: true }));
                    total++;
                });

                for (const el of raiz.querySelectorAll('*')) {
                    if (el.shadowRoot) {
                        rellenarEnTodoElDOM(el.shadowRoot);
                    }
                }
            } catch (e) {}
        }

        rellenarEnTodoElDOM(document);

        if (window._turnstileParams && typeof window._turnstileParams.callback === 'function') {
            window._turnstileParams.callback(token);
            callbackEjecutado = true;
        }

        return { total, callbackEjecutado };
    """

    resultado = driver.execute_script(script_inyectar, token) or {"total": 0, "callbackEjecutado": False}
    log(f"  -> Token aplicado (inputs={resultado['total']}, callback={resultado['callbackEjecutado']}).")
    return True

def parsear_tarjeta_resultado(tarjeta) -> str:
    """Extrae únicamente el texto del Operador actual de la tarjeta."""
    p_operador = tarjeta.find_elements(
        By.XPATH, ".//p[contains(normalize-space(), 'Operador actual:')]/following-sibling::p[1]"
    )
    if p_operador:
        texto = p_operador[0].text.strip()
        if texto:
            return texto

    return "No encontrado / Revisar pantalla"

def alcanzo_limite_diario(driver: webdriver.Chrome) -> bool:
    """Comprueba si la web de la CNMC muestra un aviso de límite de consultas alcanzado."""
    texto_pagina = driver.execute_script(
        "return (document.body && document.body.innerText) ? document.body.innerText.toLowerCase() : '';"
    )
    frases_limite = (
        "dispone de 0 nuevas búsquedas",
        "dispone de 0 nuevas busquedas",
        "0 nuevas búsquedas",
        "0 nuevas busquedas",
        "límite de consultas",
        "limite de consultas",
        "máximo de consultas",
        "maximo de consultas",
    )
    return any(frase in texto_pagina for frase in frases_limite)

def bloque_numeracion_limitado(driver: webdriver.Chrome) -> bool:
    """Detecta si la CNMC bloqueó temporalmente el bloque de numeración."""
    texto_pagina = driver.execute_script(
        "return (document.body && document.body.innerText) ? document.body.innerText.toLowerCase() : '';"
    )
    return "demasiadas consultas para este bloque" in texto_pagina

def consultar_numero(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    numero: str,
    api_key: str,
    log: Callable[[str], None],
    debe_detener: Callable[[], bool],
) -> str:
    driver.get(CONFIG["url"])
    time.sleep(CONFIG["espera_red"])

    # 1. Revisar si al cargar la página ya marca límite alcanzado (antes de gastar 2Captcha)
    if alcanzo_limite_diario(driver):
        return "LIMITE_DIARIO"
    
    if not escribir_numero(driver, wait, numero, log):
        return "Error: campo número no encontrado"

    # 2. Hacer clic en 'Buscar' para que Vue active el widget Turnstile
    try:
        hacer_clic_buscar(driver, wait, log)
        time.sleep(2)  # Dar tiempo a que aparezca el reto Turnstile
    except Exception as exc:
        log(f"  -> [AVISO] No se pudo pulsar 'Buscar': {exc}")
        return "Error al pulsar Buscar"

    # 3. Revisar si al pulsar Buscar saltó el aviso de límite diario
    if alcanzo_limite_diario(driver):
        return "LIMITE_DIARIO"

    # 4. DESPUÉS detectar el sitekey, pedir el token a 2Captcha e inyectarlo/ejecutar callback
    sitekey = obtener_sitekey_turnstile(driver)
    if sitekey:
        for intento in range(1, CONFIG["max_intentos"] + 1):
            if debe_detener():
                return "Detenido"
            log(f"  -> Intento Turnstile {intento}/{CONFIG['max_intentos']}...")
            if resolver_y_inyectar_turnstile(driver, api_key, sitekey, log):
                time.sleep(1.5)
                # Si la tarjeta de resultado aún no apareció, pulsar Buscar de nuevo con el token ya cargado
                if not driver.find_elements(*SELECTORES["tarjeta_resultado"]):
                    try:
                        hacer_clic_buscar(driver, wait, log)
                    except Exception:
                        pass
                break
    else:
        log("  -> [AVISO] No se detectó sitekey.")

    # 5. Esperar la tarjeta con el resultado O cortar al instante si sale aviso de límite diario
    num_limpio = str(numero).strip()
    espera_res = WebDriverWait(driver, CONFIG["espera_resultado"])
    try:
        espera_res.until(
            lambda d: alcanzo_limite_diario(d)
            or bloque_numeracion_limitado(d)
            or any(
                num_limpio in (t.text or "") and "Operador actual:" in (t.text or "")
                for t in d.find_elements(*SELECTORES["tarjeta_resultado"])
            )
        )
    except TimeoutException:
        log("  -> [AVISO] Tiempo de espera agotado esperando la tarjeta del número.")

    #Si salio until porque apareció el límite diario, cortar de inmediato
    if alcanzo_limite_diario(driver):
        return "LIMITE_DIARIO"

    tarjetas = driver.find_elements(*SELECTORES["tarjeta_resultado"])
    coincidentes = [
        t for t in tarjetas
        if num_limpio in (t.text or "") and "Operador actual:" in (t.text or "")
    ]
    if coincidentes:
        return parsear_tarjeta_resultado(coincidentes[-1])

    # Buscar otros mensajes de error puntuales en la página
    cuerpo = (driver.find_element(By.TAG_NAME, "body").text or "").strip()
    for linea in cuerpo.splitlines():
        linea_limpia = linea.strip()
        if any(k in linea_limpia.lower() for k in ("no se pudo", "error", "límite")):
            return linea_limpia

    return "Sin resultado (revisar verificación/red)"


def procesar_excel_con_pandas(
    ruta_excel: str,
    columna_numero: str,
    api_key: str,
    log: Callable[[str], None],
    debe_detener: Callable[[], bool],
    sin_encabezado: bool = True,
) -> str:
    if not os.path.exists(ruta_excel):
        raise FileNotFoundError(f"No existe el archivo: {ruta_excel}")

    if sin_encabezado:
        df = pd.read_excel(ruta_excel, header=None, dtype=str)
        col_num = 0
        col_op = 1  # Columna B: Operador actual

        if df.shape[1] <= col_op:
            df[col_op] = ""
        else:
            df[col_op] = df[col_op].fillna("").astype(str)
    else:
        df = pd.read_excel(ruta_excel, dtype={columna_numero: str})
        if columna_numero not in df.columns:
            raise ValueError(f"La columna '{columna_numero}' no existe. Columnas: {list(df.columns)}")

        col_op = f"{columna_numero}_operador"
        base_pos = df.columns.get_loc(columna_numero) + 1
        if col_op not in df.columns:
            df.insert(base_pos, col_op, "")
        else:
            df[col_op] = df[col_op].fillna("").astype(str)
        col_num = columna_numero

    driver = iniciar_driver()
    wait = WebDriverWait(driver, CONFIG["timeout"])

    try:
        total = len(df)
        for idx, fila in df.iterrows():
            if debe_detener():
                log("[AVISO] Proceso detenido por el usuario.")
                break

            valor_raw = fila[col_num]
            if pd.isna(valor_raw) or str(valor_raw).strip() == "":
                log(f"[{idx + 1}/{total}] Fila vacía, se omite.")
                continue

            numero = str(valor_raw).strip()
            # Saltar si la Columna B ya tiene un resultado válido
            resultado_previo = str(fila[col_op]).strip()
            if resultado_previo and not resultado_previo.startswith(("Error", "Sin resultado", "No encontrado")):
                log(f"[{idx + 1}/{total}] Número {numero} ya consultado ({resultado_previo}), se omite.")
                continue

            log(f"[{idx + 1}/{total}] Consultando número: {numero}")

            try:
                operador = consultar_numero(driver, wait, numero, api_key, log, debe_detener)
            except Exception as exc:
                operador = f"Error fila: {type(exc).__name__}"
                log(f"  -> [AVISO] Excepción en fila {idx + 1}: {repr(exc)}")

            # Si se alcanzó el límite de 100 consultas, detener sin sobrescribir la fila
            if operador == "LIMITE_DIARIO":
                log("[ALTO] Se alcanzó el límite de 100 consultas diarias de la CNMC. Proceso detenido.")
                break

            log(f"[{idx + 1}/{total}] Operador: {operador}")

            df.at[idx, col_op] = operador
            df.to_excel(ruta_excel, index=False, header=not sin_encabezado)
            log(f"  -> Guardado en Excel (fila {idx + 1}, Columna B).")

    finally:
        driver.quit()

    return ruta_excel