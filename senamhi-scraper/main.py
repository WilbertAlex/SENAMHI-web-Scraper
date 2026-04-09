"""
senamhi_scraper.py — Scraper optimizado para SENAMHI
=====================================================
- Pregunta interactivamente qué región descargar
- Descarga TODOS los años disponibles por defecto
- Separa CSVs por TIPO de estación (HID / MET / etc.)
- Selenium puro pero optimizado: abre el popup UNA SOLA VEZ
  por estación y recorre todos los meses sin recargar la página.

Instalar:
    pip install beautifulsoup4 selenium webdriver-manager pandas lxml
"""

import re
import time
import logging
from pathlib import Path
from collections import Counter

from bs4 import BeautifulSoup
import pandas as pd

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException, NoSuchElementException
from webdriver_manager.chrome import ChromeDriverManager

# ─────────────────────────────────────────────
#  DEPARTAMENTOS
# ─────────────────────────────────────────────
DEPARTAMENTOS = {
    "1":  "amazonas",    "2":  "ancash",       "3":  "apurimac",
    "4":  "arequipa",    "5":  "ayacucho",     "6":  "cajamarca",
    "7":  "callao",      "8":  "cusco",        "9":  "huancavelica",
    "10": "huanuco",     "11": "ica",          "12": "junin",
    "13": "la_libertad", "14": "lambayeque",   "15": "lima",
    "16": "loreto",      "17": "madre_de_dios","18": "moquegua",
    "19": "pasco",       "20": "piura",        "21": "puno",
    "22": "san_martin",  "23": "tacna",        "24": "tumbes",
    "25": "ucayali",
}

OUTPUT_DIR = "data/processed"
LOG_DIR    = "logs"

Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(f"{LOG_DIR}/scraper.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger(__name__)

BASE_URL = "https://www.senamhi.gob.pe"


# ─────────────────────────────────────────────
#  UTILIDADES
# ─────────────────────────────────────────────
def nombre_seguro(texto: str) -> str:
    return re.sub(r"[^\w\s-]", "", texto).strip().replace(" ", "_")


def seleccionar_region() -> str:
    print("\n" + "="*60)
    print("  SENAMHI — Descargador de Datos de Estaciones")
    print("="*60)
    print("  Departamentos disponibles:\n")
    for num, dep in sorted(DEPARTAMENTOS.items(), key=lambda x: int(x[0])):
        print(f"    {num:>2}. {dep.replace('_', ' ').title()}")
    print()
    while True:
        entrada = input("  Ingresa el número o nombre del departamento: ").strip()
        if entrada in DEPARTAMENTOS:
            elegido = DEPARTAMENTOS[entrada]
            break
        slug = entrada.lower().replace(" ", "_")
        if slug in DEPARTAMENTOS.values():
            elegido = slug
            break
        print(f"  ⚠  '{entrada}' no reconocido. Intenta de nuevo.")
    print(f"\n  ✔ Región seleccionada: {elegido.replace('_', ' ').title()}\n")
    return elegido


# ─────────────────────────────────────────────
#  DRIVER
# ─────────────────────────────────────────────
def crear_driver() -> webdriver.Chrome:
    opts = webdriver.ChromeOptions()
    opts.add_argument("--start-maximized")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)
    service = Service(ChromeDriverManager().install())
    driver  = webdriver.Chrome(service=service, options=opts)
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"},
    )
    return driver


# ─────────────────────────────────────────────
#  LEER ESTACIONES DEL MAPA
# ─────────────────────────────────────────────
def obtener_estaciones(driver, departamento: str) -> list[dict]:
    url = f"{BASE_URL}/main.php?dp={departamento}&p=estaciones"
    driver.switch_to.default_content()
    driver.get(url)

    print("\n" + "="*60)
    print("  Si aparece Cloudflare, resuélvelo en el navegador.")
    print("  Espera que carguen los marcadores H y M en el mapa.")
    print("="*60)
    input("\n  Presiona ENTER cuando el mapa esté listo...\n")

    iframe_mapa = WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.TAG_NAME, "iframe"))
    )
    driver.switch_to.frame(iframe_mapa)
    WebDriverWait(driver, 20).until(
        EC.presence_of_element_located(
            (By.CSS_SELECTOR, "img.leaflet-marker-icon[title]")
        )
    )
    time.sleep(2)

    marcadores = driver.find_elements(
        By.CSS_SELECTOR, "img.leaflet-marker-icon[title]"
    )
    estaciones, vistos = [], set()
    for m in marcadores:
        titulo = (m.get_attribute("title") or "").strip()
        if not titulo or titulo in vistos:
            continue
        vistos.add(titulo)
        partes = titulo.split()
        estaciones.append({
            "nombre_completo": titulo,
            "codigo":  partes[-1] if partes else titulo,
            "tipo":    partes[-2] if len(partes) >= 2 else "?",
        })

    log.info(f"Estaciones únicas encontradas: {len(estaciones)}")
    for tipo, n in sorted(Counter(e["tipo"] for e in estaciones).items()):
        log.info(f"  Tipo {tipo}: {n} estaciones")

    return estaciones


# ─────────────────────────────────────────────
#  PARSEAR TABLA HTML
# ─────────────────────────────────────────────
def parsear_tabla_html(html: str, codigo: str, nombre: str,
                       tipo: str, departamento: str, periodo: str) -> list[dict]:
    soup      = BeautifulSoup(html, "lxml")
    resultado = []
    for tabla in soup.find_all("table"):
        filas = tabla.find_all("tr")
        if len(filas) < 2:
            continue
        enc = [td.get_text(strip=True) for td in filas[0].find_all(["th", "td"])]
        if len(enc) < 2:
            continue
        for fila in filas[1:]:
            celdas = fila.find_all(["td", "th"])
            if not celdas:
                continue
            vals = [c.get_text(strip=True) for c in celdas]
            while len(vals) < len(enc):
                vals.append("")
            row = dict(zip(enc, vals[:len(enc)]))
            row.update(
                estacion_codigo=codigo,
                estacion_nombre=nombre,
                estacion_tipo=tipo,
                departamento=departamento,
                periodo=periodo,
            )
            resultado.append(row)
    return resultado


# ─────────────────────────────────────────────
#  EXTRAER UN PERIODO  (dentro del popup nivel 2)
# ─────────────────────────────────────────────
def extraer_periodo(driver, periodo: str, codigo: str, nombre: str,
                    tipo: str, departamento: str) -> list[dict]:
    """
    Estando ya dentro del iframe del popup (nivel 2):
      1. Cambia el <select id=CBOFiltro> al periodo indicado
      2. Entra al iframe contenedor y parsea la tabla
      3. Vuelve al nivel 2
    """
    try:
        select_elem = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.ID, "CBOFiltro"))
        )
        driver.execute_script(
            """
            arguments[0].value = arguments[1];
            arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
            if (arguments[0].form) arguments[0].form.submit();
            """,
            select_elem, periodo
        )
        time.sleep(3)

        # Buscar iframe contenedor (por nombre/id o fallback al último)
        iframes = driver.find_elements(By.TAG_NAME, "iframe")
        iframe_cont = None
        for ifr in iframes:
            id_  = ifr.get_attribute("id")   or ""
            name = ifr.get_attribute("name") or ""
            if "contenedor" in id_.lower() or "contenedor" in name.lower():
                iframe_cont = ifr
                break
        if not iframe_cont and iframes:
            iframe_cont = iframes[-1]
        if not iframe_cont:
            return []

        driver.switch_to.frame(iframe_cont)
        time.sleep(1.5)
        html  = driver.page_source
        filas = parsear_tabla_html(html, codigo, nombre, tipo, departamento, periodo)
        driver.switch_to.parent_frame()
        return filas

    except Exception as e:
        log.debug(f"    extraer_periodo {periodo}: {type(e).__name__}: {str(e)[:80]}")
        try:
            driver.switch_to.parent_frame()
        except Exception:
            pass
        return []


# ─────────────────────────────────────────────
#  PROCESAR UNA ESTACIÓN
# ─────────────────────────────────────────────
def procesar_estacion(driver, estacion: dict,
                      departamento: str, url_principal: str) -> list[dict]:
    """
    Abre el popup UNA SOLA VEZ por estación y extrae todos los periodos
    sin recargar la página principal entre cada mes/año.
    """
    nombre      = estacion["nombre_completo"]
    codigo      = estacion["codigo"]
    tipo        = estacion["tipo"]
    primer_word = nombre.split()[0]

    for intento in range(1, 4):
        try:
            # 1. Cargar página principal + entrar al iframe del mapa
            driver.switch_to.default_content()
            driver.get(url_principal)
            time.sleep(2.5)

            iframe_mapa = WebDriverWait(driver, 15).until(
                EC.presence_of_element_located((By.TAG_NAME, "iframe"))
            )
            driver.switch_to.frame(iframe_mapa)
            WebDriverWait(driver, 20).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "img.leaflet-marker-icon[title]")
                )
            )
            time.sleep(1.5)

            # 2. Click en el marcador de esta estación
            marcador = None
            for selector in [
                f"img.leaflet-marker-icon[title*='{primer_word}']",
                f"img.leaflet-marker-icon[title*='{codigo}']",
            ]:
                try:
                    marcador = driver.find_element(By.CSS_SELECTOR, selector)
                    break
                except NoSuchElementException:
                    continue

            if not marcador:
                log.warning(f"  Marcador no encontrado: {nombre}")
                return []

            driver.execute_script("arguments[0].click();", marcador)
            time.sleep(3.5)

            # 3. Entrar al iframe del popup (nivel 2)
            iframe_popup = WebDriverWait(driver, 12).until(
                EC.presence_of_element_located((By.TAG_NAME, "iframe"))
            )
            driver.switch_to.frame(iframe_popup)
            time.sleep(2.5)

            # 4. Click en pestaña "Tabla"
            for sel in ["#tabla-tab", "a[href='#tabla']",
                        "a[id*='tabla']", "li a[href*='tabla']"]:
                try:
                    tab = driver.find_element(By.CSS_SELECTOR, sel)
                    driver.execute_script("arguments[0].click();", tab)
                    time.sleep(1.5)
                    break
                except NoSuchElementException:
                    continue

            # 5. Leer todos los periodos disponibles
            select_elem = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.ID, "CBOFiltro"))
            )
            opciones = select_elem.find_elements(By.TAG_NAME, "option")
            periodos = [
                opt.get_attribute("value")
                for opt in opciones
                if re.match(r"\d{6}", opt.get_attribute("value") or "")
            ]

            if not periodos:
                log.info(f"  Sin periodos disponibles: {nombre}")
                return []

            log.info(f"  Periodos disponibles: {len(periodos)}  "
                     f"({periodos[0]} → {periodos[-1]})")

            # 6. Extraer cada periodo SIN salir del popup
            datos = []
            for periodo in periodos:
                filas = extraer_periodo(
                    driver, periodo, codigo, nombre, tipo, departamento
                )
                if filas:
                    datos.extend(filas)
                    log.info(f"    {periodo}: {len(filas)} filas OK")
                else:
                    log.debug(f"    {periodo}: sin datos")

            return datos

        except TimeoutException as e:
            log.warning(f"  Timeout intento {intento}/3: {str(e)[:60]}")
            time.sleep(3)
        except Exception as e:
            log.warning(f"  Error intento {intento}/3: {type(e).__name__}: {str(e)[:80]}")
            time.sleep(3)

    log.error(f"  Fallida tras 3 intentos: {nombre}")
    return []


# ─────────────────────────────────────────────
#  GUARDAR  (estructura: depto / tipo / nombre / año.csv)
# ─────────────────────────────────────────────
def guardar_datos(datos: list[dict], estacion: dict, departamento: str) -> None:
    if not datos:
        return
    tipo   = nombre_seguro(estacion["tipo"])
    nombre = nombre_seguro(estacion["nombre_completo"])

    df = pd.DataFrame(datos).drop_duplicates()
    df["_anio"] = df["periodo"].str[:4]

    for anio, grupo in df.groupby("_anio"):
        grupo   = grupo.drop(columns=["_anio"])
        carpeta = Path(OUTPUT_DIR) / departamento / tipo / nombre
        carpeta.mkdir(parents=True, exist_ok=True)
        archivo = carpeta / f"{anio}.csv"
        grupo.to_csv(archivo, index=False, encoding="utf-8-sig")
        log.info(f"  GUARDADO: {tipo}/{nombre}/{anio}.csv ({len(grupo)} filas)")


# ─────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────
def main():
    departamento  = seleccionar_region()
    url_principal = f"{BASE_URL}/main.php?dp={departamento}&p=estaciones"

    driver = crear_driver()

    try:
        # Leer estaciones del mapa
        estaciones = obtener_estaciones(driver, departamento)
        if not estaciones:
            log.error("No se encontraron estaciones. Saliendo.")
            return

        # Filtro por tipo
        tipos_disponibles = sorted(set(e["tipo"] for e in estaciones))
        print("\n  Tipos de estación encontrados:")
        for t in tipos_disponibles:
            n = sum(1 for e in estaciones if e["tipo"] == t)
            print(f"    {t}: {n} estaciones")
        print("    ALL: Todas")
        sel = input(
            "\n  ¿Qué tipo(s) descargar? (separados por coma, o ALL): "
        ).strip().upper()

        if not sel or sel == "ALL":
            estaciones_filtradas = estaciones
        else:
            tipos_sel = {t.strip() for t in sel.split(",")}
            estaciones_filtradas = [e for e in estaciones if e["tipo"] in tipos_sel]

        total = len(estaciones_filtradas)
        log.info(f"Estaciones a procesar: {total}")

        # Procesar
        todos_datos   = []
        estaciones_ok = 0

        for idx, estacion in enumerate(estaciones_filtradas, 1):
            nombre = estacion["nombre_completo"]
            log.info(f"\n[{idx}/{total}] {nombre}  (tipo={estacion['tipo']})")

            datos = procesar_estacion(driver, estacion, departamento, url_principal)

            if datos:
                guardar_datos(datos, estacion, departamento)
                todos_datos.extend(datos)
                estaciones_ok += 1
            else:
                log.info(f"  Sin datos: {nombre}")

        # Consolidados finales por tipo + global
        if todos_datos:
            df_total = pd.DataFrame(todos_datos).drop_duplicates()

            for tipo_est, grupo_tipo in df_total.groupby("estacion_tipo"):
                safe = nombre_seguro(tipo_est)
                out  = Path(OUTPUT_DIR) / f"CONSOLIDADO_{departamento}_{safe}.csv"
                grupo_tipo.to_csv(out, index=False, encoding="utf-8-sig")
                log.info(f"CONSOLIDADO {tipo_est}: {out}  ({len(grupo_tipo)} filas)")

            out_global = Path(OUTPUT_DIR) / f"CONSOLIDADO_{departamento}.csv"
            df_total.to_csv(out_global, index=False, encoding="utf-8-sig")
            log.info(f"CONSOLIDADO GLOBAL: {out_global}  ({len(df_total)} filas)")

        log.info(f"\nFIN — {estaciones_ok}/{total} estaciones con datos")

    finally:
        input("\n  Presiona ENTER para cerrar el navegador...")
        driver.quit()


if __name__ == "__main__":
    main()