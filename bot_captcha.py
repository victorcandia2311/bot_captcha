import os
import time
from dotenv import load_dotenv
from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from twocaptcha import TwoCaptcha


# ==========================================
# 1. CONFIGURACIÓN
# ==========================================
load_dotenv()

CONFIG = {
    "url": "https://numeracionyoperadores.cnmc.es/portabilidad/movil",
    "api_key": os.getenv("TWOCAPTCHA_API_KEY", "TU_API_KEY_DE_2CAPTCHA"),
    "max_intentos": 2,
    "timeout": 15,
}

# Ajusta estos selectores inspeccionando el HTML real con DevTools (F12)
SELECTORES = {
    "contenedor_turnstile": (By.CSS_SELECTOR, ".cf-turnstile, [data-sitekey]"),
    "input_token": 'input[name="cf-turnstile-response"]',
    "btn_enviar": (By.CSS_SELECTOR, "button[type='submit']"),
    "mensaje_error": (By.CSS_SELECTOR, ".error-captcha, .alert-danger"),
}


# ==========================================
# 2. FUNCIONES AUXILIARES
# ==========================================
def iniciar_driver() -> webdriver.Chrome:
    """Inicializa el navegador Chrome y fuerza la apertura de Shadow DOMs cerrados."""
    options = webdriver.ChromeOptions()
    driver = webdriver.Chrome(options=options)
    
    # Inyectar script antes de que cargue la web para abrir #shadow-root (closed)
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
    "source": """
        // 1. Abrir Shadow DOMs cerrados
        const origAttachShadow = Element.prototype.attachShadow;
        Element.prototype.attachShadow = function(options) {
            if (options && options.mode === 'closed') {
                options.mode = 'open';
            }
            return origAttachShadow.call(this, options);
        };

        // 2. Interceptar turnstile.render para capturar el callback real de Vue
        window._turnstileCallback = null;
        const interval = setInterval(() => {
            if (window.turnstile && window.turnstile.render) {
                const origRender = window.turnstile.render;
                window.turnstile.render = function(container, params) {
                    if (params && typeof params.callback === 'function') {
                        window._turnstileCallback = params.callback;
                    }
                    return origRender.apply(this, arguments);
                };
                clearInterval(interval);
            }
        }, 50);
    """
})
    
    driver.set_page_load_timeout(25)
    return driver


def obtener_sitekey(driver: webdriver.Chrome, wait: WebDriverWait) -> str:
    """Busca el sitekey en Shadow DOMs, en el DOM principal o en el src del iframe de Turnstile."""
    def buscar_sitekey(d):
        return d.execute_script("""
            function extraerSitekey(raiz) {
                // 1. Buscar atributo data-sitekey directamente
                const el = raiz.querySelector('[data-sitekey]');
                if (el && el.getAttribute('data-sitekey')) {
                    return el.getAttribute('data-sitekey');
                }

                // 2. Buscar en el src del iframe de Cloudflare Turnstile
                const iframes = raiz.querySelectorAll('iframe');
                for (const iframe of iframes) {
                    const src = iframe.src || '';
                    if (src.includes('https://cloudflare.com')) {
                        // Formato típico: .../turnstile/if/ov2/av0/rcv0/0/0x4AAAAAAA.../light/normal
                        const match = src.match(/\\/(0x[a-zA-Z0-9_-]{10,})\\//);
                        if (match) return match[1];
                    }
                }

                // 3. Buscar recursivamente dentro de los Shadow Roots abiertos
                for (const nodo of raiz.querySelectorAll('*')) {
                    if (nodo.shadowRoot) {
                        const encontrado = extraerSitekey(nodo.shadowRoot);
                        if (encontrado) return encontrado;
                    }
                }
                return null;
            }
            return extraerSitekey(document);
        """)

    sitekey = wait.until(buscar_sitekey)
    if not sitekey:
        raise ValueError("No se encontró el sitekey de Turnstile.")
    return sitekey.strip()


def resolver_turnstile_2captcha(api_key: str, sitekey: str, url: str) -> str | None:
    """Solicita a 2Captcha la resolución de Cloudflare Turnstile y devuelve el token."""
    solver = TwoCaptcha(api_key)
    try:
        resultado = solver.turnstile(sitekey=sitekey, url=url)
        return resultado.get("code")
    except Exception as exc:
        print(f"[ERROR] 2Captcha falló al resolver Turnstile: {exc}")
        return None


def inyectar_token_y_enviar(driver: webdriver.Chrome, wait: WebDriverWait, token: str) -> None:
    """Inyecta el token en el input oculto (si existe) y dispara el callback de Turnstile."""
    selector_css = SELECTORES["input_token"]
    ejecuto_callback = driver.execute_script(
        """
        const token = arguments[0];
        const selector = arguments[1];

        function buscarEnTodoElDOM(raiz, sel) {
            let encontrados = Array.from(raiz.querySelectorAll(sel));
            for (const el of raiz.querySelectorAll('*')) {
                if (el.shadowRoot) {
                    encontrados = encontrados.concat(buscarEnTodoElDOM(el.shadowRoot, sel));
                }
            }
            return encontrados;
        }

        // 1. Rellenar el input si existe en el DOM o Shadow DOM
        const campos = buscarEnTodoElDOM(document, selector);
        campos.forEach((campo) => {
            campo.value = token;
            campo.dispatchEvent(new Event('input', { bubbles: true }));
            campo.dispatchEvent(new Event('change', { bubbles: true }));
        });

        // 2. Ejecutar directamente el callback capturado de Turnstile/Vue
        if (typeof window._turnstileCallback === 'function') {
            window._turnstileCallback(token);
            return true;
        }
        return false;
        """,
        token,
        selector_css,
    )

    # Solo hacer clic en enviar si NO se disparó el callback automático de Vue
    if not ejecuto_callback:
        boton = wait.until(EC.element_to_be_clickable(SELECTORES["btn_enviar"]))
        boton.click()



def verificar_resultado(driver: webdriver.Chrome, url_inicial: str) -> bool:
    """Comprueba si el envío avanzó o si sigue mostrando error."""
    time.sleep(2)
    if driver.current_url != url_inicial:
        return True

    errores = driver.find_elements(*SELECTORES["mensaje_error"])
    return len(errores) == 0


# ==========================================
# 3. FLUJO PRINCIPAL
# ==========================================
def ejecutar_bot() -> None:
    if not CONFIG["api_key"] or CONFIG["api_key"] == "TU_API_KEY_DE_2CAPTCHA":
        print("[ERROR] Configura TWOCAPTCHA_API_KEY en tu archivo .env antes de ejecutar.")
        return

    driver = iniciar_driver()
    wait = WebDriverWait(driver, CONFIG["timeout"])
    resuelto = False

    try:
        driver.get(CONFIG["url"])
        url_inicial = driver.current_url

        for intento in range(1, CONFIG["max_intentos"] + 1):
            print(f"\n--- Intento {intento} de {CONFIG['max_intentos']} ---")

            try:
                sitekey = obtener_sitekey(driver, wait)
                print(f"[INFO] sitekey detectado: {sitekey}")
            except (TimeoutException, ValueError) as exc:
                print(f"[ERROR] No se pudo obtener el sitekey: {exc}")
                break

            token = resolver_turnstile_2captcha(CONFIG["api_key"], sitekey, driver.current_url)
            if not token:
                continue

            print("[INFO] Token de Turnstile recibido; inyectando y enviando...")
            inyectar_token_y_enviar(driver, wait, token)

            if verificar_resultado(driver, url_inicial):
                print("[ÉXITO] Turnstile validado y formulario enviado.")
                resuelto = True
                break

            print("[AVISO] El envío no avanzó; recargando para reintentar...")
            driver.refresh()

        if not resuelto:
            print("[FIN] No se logró completar el envío tras los reintentos.")

    finally:
        time.sleep(3)
        driver.quit()


if __name__ == "__main__":
    ejecutar_bot()