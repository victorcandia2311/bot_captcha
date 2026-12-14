import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from dotenv import load_dotenv

CARPETA_ACTUAL = str(Path(__file__).resolve().parent)
if CARPETA_ACTUAL not in sys.path:
    sys.path.insert(0, CARPETA_ACTUAL)

from procesador_excel import procesar_excel_con_pandas

load_dotenv()


class BotApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Bot de Consulta Excel - 2Captcha Turnstile")
        self.root.geometry("780x540")

        self.log_queue: queue.Queue[str] = queue.Queue()
        self.stop_event = threading.Event()
        self.worker_thread: threading.Thread | None = None

        self.ruta_var = tk.StringVar()
        self.sin_encabezado_var = tk.BooleanVar(value=True)
        self.columna_var = tk.StringVar(value="numero")
        self.api_key_var = tk.StringVar(value=os.getenv("TWOCAPTCHA_API_KEY", ""))

        self._construir_ui()
        self._procesar_cola_logs()

    def _construir_ui(self) -> None:
        marco = ttk.Frame(self.root, padding=12)
        marco.pack(fill=tk.BOTH, expand=True)

        # Fila 0: Selector de archivo Excel
        ttk.Label(marco, text="Archivo Excel (.xlsx):").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(marco, textvariable=self.ruta_var, width=58).grid(
            row=0, column=1, padx=6, pady=4, sticky=tk.EW
        )
        ttk.Button(marco, text="Examinar...", command=self._seleccionar_excel).grid(
            row=0, column=2, pady=4
        )

        # Fila 1: Checkbox para Excels sin encabezados (como Columna A desde fila 1)
        ttk.Checkbutton(
            marco,
            text="El Excel no tiene fila de encabezados (lee Columna A desde fila 1 y escribe en Columna B)",
            variable=self.sin_encabezado_var,
            command=self._actualizar_estado_columna,
        ).grid(row=1, column=0, columnspan=3, padx=2, pady=4, sticky=tk.W)

        # Fila 2: Nombre de columna (solo cuando el Excel sí tiene encabezados)
        ttk.Label(marco, text="Columna de números:").grid(row=2, column=0, sticky=tk.W, pady=4)
        self.entrada_columna = ttk.Entry(marco, textvariable=self.columna_var, width=25)
        self.entrada_columna.grid(row=2, column=1, padx=6, pady=4, sticky=tk.W)

        # Fila 3: API Key de 2Captcha
        ttk.Label(marco, text="2Captcha API Key:").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Entry(marco, textvariable=self.api_key_var, width=58, show="*").grid(
            row=3, column=1, padx=6, pady=4, sticky=tk.EW
        )

        # Fila 4: Botones de acción
        botones = ttk.Frame(marco)
        botones.grid(row=4, column=0, columnspan=3, pady=10, sticky=tk.W)

        self.btn_iniciar = ttk.Button(botones, text="Iniciar consulta", command=self._iniciar_proceso)
        self.btn_iniciar.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_detener = ttk.Button(
            botones, text="Detener", command=self._detener_proceso, state=tk.DISABLED
        )
        self.btn_detener.pack(side=tk.LEFT)

        # Fila 5 y 6: Consola de salida en vivo
        ttk.Label(marco, text="Consola en tiempo real:").grid(
            row=5, column=0, columnspan=3, sticky=tk.W, pady=(4, 2)
        )

        self.consola = scrolledtext.ScrolledText(
            marco,
            height=18,
            state=tk.DISABLED,
            bg="#1e1e1e",
            fg="#d4d4d4",
            font=("Consolas", 10),
        )
        self.consola.grid(row=6, column=0, columnspan=3, sticky=tk.NSEW, pady=4)

        marco.columnconfigure(1, weight=1)
        marco.rowconfigure(6, weight=1)

        self._actualizar_estado_columna()

    def _actualizar_estado_columna(self) -> None:
        if self.sin_encabezado_var.get():
            self.entrada_columna.configure(state=tk.DISABLED)
        else:
            self.entrada_columna.configure(state=tk.NORMAL)

    def _seleccionar_excel(self) -> None:
        archivo = filedialog.askopenfilename(
            title="Selecciona el archivo Excel",
            filetypes=[("Archivos Excel", "*.xlsx")],
        )
        if archivo:
            self.ruta_var.set(archivo)

    def _log(self, mensaje: str) -> None:
        self.log_queue.put(mensaje)

    def _procesar_cola_logs(self) -> None:
        while not self.log_queue.empty():
            msg = self.log_queue.get_nowait()
            self.consola.configure(state=tk.NORMAL)
            self.consola.insert(tk.END, msg + "\n")
            self.consola.see(tk.END)
            self.consola.configure(state=tk.DISABLED)
        self.root.after(100, self._procesar_cola_logs)

    def _iniciar_proceso(self) -> None:
        ruta = self.ruta_var.get().strip()
        sin_encabezado = self.sin_encabezado_var.get()
        columna = self.columna_var.get().strip()
        api_key = self.api_key_var.get().strip()

        if not ruta:
            messagebox.showwarning("Falta archivo", "Selecciona primero un archivo Excel (.xlsx).")
            return
        if not sin_encabezado and not columna:
            messagebox.showwarning("Falta columna", "Indica el nombre de la columna donde están los números.")
            return
        if not api_key:
            messagebox.showwarning("Falta API Key", "Ingresa tu API Key de 2Captcha.")
            return

        self.stop_event.clear()
        self.btn_iniciar.configure(state=tk.DISABLED)
        self.btn_detener.configure(state=tk.NORMAL)

        modo_texto = "sin encabezados (Columna A)" if sin_encabezado else f"columna '{columna}'"
        self._log(f"Iniciando proceso con '{os.path.basename(ruta)}' ({modo_texto})...")

        self.worker_thread = threading.Thread(
            target=self._ejecutar_en_hilo,
            args=(ruta, columna, api_key, sin_encabezado),
            daemon=True,
        )
        self.worker_thread.start()

    def _detener_proceso(self) -> None:
        self.stop_event.set()
        self._log("Solicitando detención al finalizar la consulta actual...")

    def _ejecutar_en_hilo(
        self, ruta: str, columna: str, api_key: str, sin_encabezado: bool
    ) -> None:
        try:
            salida = procesar_excel_con_pandas(
                ruta_excel=ruta,
                columna_numero=columna,
                api_key=api_key,
                log=self._log,
                debe_detener=self.stop_event.is_set,
                sin_encabezado=sin_encabezado,
            )
            self._log(f"[COMPLETADO] Archivo actualizado: {salida}")
        except Exception as exc:
            self._log(f"[ERROR CRÍTICO] {exc}")
        finally:
            self.root.after(0, self._restaurar_botones)

    def _restaurar_botones(self) -> None:
        self.btn_iniciar.configure(state=tk.NORMAL)
        self.btn_detener.configure(state=tk.DISABLED)


if __name__ == "__main__":
    root = tk.Tk()
    app = BotApp(root)
    root.mainloop()