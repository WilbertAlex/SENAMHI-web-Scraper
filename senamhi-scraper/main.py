
import time
import re
import logging
from pathlib import Path
from datetime import datetime

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By
from selenium.common.exceptions import TimeoutException, NoSuchElementException
from webdriver_manager.chrome import ChromeDriverManager
from bs4 import BeautifulSoup
import pandas as pd

# CONFIGURACION — cambia aqui
DEPARTAMENTO = "loreto"
FECHA_INICIO = "None"
FECHA_FIN    = "None"
OUTPUT_DIR   = "data/processed"
LOG_DIR      = "logs"

Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(f"{LOG_DIR}/scraper.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

# UTILIDADES
def meses_en_rango(inicio: str, fin: str) -> set:
    """Devuelve set de strings YYYYMM entre dos fechas."""
    d_ini = datetime.strptime(inicio, "%Y-%m-%d").replace(day=1)
    d_fin = datetime.strptime(fin,    "%Y-%m-%d").replace(day=1)
    meses = set()
    actual = d_ini
    while actual <= d_fin:
        meses.add(actual.strftime("%Y%m"))
        mes = actual.month + 1
        ano = actual.year + (1 if mes > 12 else 0)
        actual = actual.replace(year=ano, month=(mes - 1) % 12 + 1)
    return meses

MESES_OBJETIVO = None  # None = todos los meses disponibles
log.info("Modo: descargar TODOS los meses disponibles por estacion")

def nombre_seguro(texto: str) -> str:
    return re.sub(r'[^\w\s-]', '', texto).strip().replace(' ', '_')

# DRIVER
def crear_driver() -> webdriver.Chrome:
    opts = webdriver.ChromeOptions()
    opts.add_argument("--start-maximized")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_experimental_option("excludeSwitches", ["enable-automation"])
    opts.add_experimental_option("useAutomationExtension", False)

    service = Service(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service, options=opts)

    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
    })
    return driver

# PARSEO DE TABLA HTML
def parsear_tabla(html: str, codigo: str, nombre: str, tipo: str, mes: str) -> list:
    """Extrae filas de la tabla de datos del iframe contenedor."""
    soup = BeautifulSoup(html, "lxml")
    resultado = []

    for tabla in soup.find_all("table"):
        filas = tabla.find_all("tr")
        if len(filas) < 2:
            continue

        # Encabezados
        encabezados = [
            td.get_text(strip=True)
            for td in filas[0].find_all(["th", "td"])
        ]
        if len(encabezados) < 2:
            continue

        for fila in filas[1:]:
            celdas = fila.find_all(["td", "th"])
            if not celdas:
                continue
            valores = [c.get_text(strip=True) for c in celdas]
            # Ajustar longitud
            while len(valores) < len(encabezados):
                valores.append("")
            fila_dict = dict(zip(encabezados, valores[:len(encabezados)]))
            # Metadatos
            fila_dict["estacion_codigo"] = codigo
            fila_dict["estacion_nombre"] = nombre
            fila_dict["estacion_tipo"]   = tipo
            fila_dict["departamento"]    = DEPARTAMENTO
            fila_dict["mes"]             = mes
            resultado.append(fila_dict)

    return resultado

# SELECCIONAR MES Y EXTRAER DATOS
def extraer_mes(driver, mes: str, codigo: str, nombre: str, tipo: str) -> list:
    """
    Estando ya dentro del iframe NIVEL 2 (popup):
    1. Selecciona el mes en CBOFiltro via JavaScript
    2. Espera que el iframe contenedor cargue
    3. Entra al iframe contenedor y extrae la tabla
    4. Regresa al nivel 2
    """
    try:
        # Seleccionar mes via JavaScript (evita error de visibilidad)
        select_elem = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.ID, "CBOFiltro"))
        )
        driver.execute_script(
            """
            arguments[0].value = arguments[1];
            arguments[0].dispatchEvent(new Event('change', {bubbles: true}));
            arguments[0].form && arguments[0].form.submit();
            """,
            select_elem, mes
        )
        time.sleep(4)  # Esperar que el iframe contenedor recargue

        # Entrar al iframe contenedor via JavaScript (evita error de visibilidad)
        iframes = driver.find_elements(By.TAG_NAME, "iframe")
        iframe_contenedor = None
        for ifr in iframes:
            ifr_id = ifr.get_attribute("id") or ""
            ifr_name = ifr.get_attribute("name") or ""
            if "contenedor" in ifr_id or "contenedor" in ifr_name:
                iframe_contenedor = ifr
                break

        if not iframe_contenedor and iframes:
            # Usar el ultimo iframe como fallback
            iframe_contenedor = iframes[-1]

        if not iframe_contenedor:
            log.debug(f"    {mes}: no se encontro iframe contenedor")
            return []

        driver.switch_to.frame(iframe_contenedor)
        time.sleep(2)

        html = driver.page_source
        filas = parsear_tabla(html, codigo, nombre, tipo, mes)

        # Volver al nivel 2
        driver.switch_to.parent_frame()
        return filas

    except Exception as e:
        log.debug(f"    Error en mes {mes}: {type(e).__name__}: {str(e)[:80]}")
        try:
            driver.switch_to.parent_frame()
        except Exception:
            pass
        return []

# PROCESAR UNA ESTACION

def procesar_estacion(driver, estacion: dict, url_principal: str) -> list:
    """
    Navega hasta la estacion y extrae todos los meses del rango.
    Retorna lista de filas de datos.
    """
    nombre       = estacion["nombre_completo"]
    codigo       = estacion["codigo"]
    tipo         = estacion["tipo"]
    primer_word  = nombre.split()[0]

    for intento in range(1, 4):  # 3 intentos
        try:
            #  Ir a la pagina principal y entrar al iframe del mapa 
            driver.switch_to.default_content()
            driver.get(url_principal)
            time.sleep(3)

            iframe_mapa = WebDriverWait(driver, 15).until(
                EC.presence_of_element_located((By.TAG_NAME, "iframe"))
            )
            driver.switch_to.frame(iframe_mapa)

            # Esperar marcadores
            WebDriverWait(driver, 20).until(
                EC.presence_of_element_located(
                    (By.CSS_SELECTOR, "img.leaflet-marker-icon[title]")
                )
            )
            time.sleep(2)

            #  Click en marcador de esta estacion 
            try:
                marcador = driver.find_element(
                    By.CSS_SELECTOR,
                    f"img.leaflet-marker-icon[title*='{primer_word}']"
                )
            except NoSuchElementException:
                log.warning(f"  Marcador no encontrado: {nombre}")
                return []

            driver.execute_script("arguments[0].click();", marcador)
            time.sleep(4)

            #  Entrar al iframe del popup (nivel 2) 
            iframe_popup = WebDriverWait(driver, 12).until(
                EC.presence_of_element_located((By.TAG_NAME, "iframe"))
            )
            driver.switch_to.frame(iframe_popup)
            time.sleep(3)

            #  Click en pestana Tabla 
            for selector_tab in ["#tabla-tab", "a[href='#tabla']", "a[id*='tabla']"]:
                try:
                    tab = driver.find_element(By.CSS_SELECTOR, selector_tab)
                    driver.execute_script("arguments[0].click();", tab)
                    time.sleep(2)
                    break
                except NoSuchElementException:
                    continue

            #  Obtener meses disponibles ─
            select_elem = WebDriverWait(driver, 10).until(
                EC.presence_of_element_located((By.ID, "CBOFiltro"))
            )
            opciones = select_elem.find_elements(By.TAG_NAME, "option")
            meses_disponibles = [
                opt.get_attribute("value")
                for opt in opciones
                if re.match(r'\d{6}', opt.get_attribute("value") or "")
            ]

            meses_a_procesar = meses_disponibles if MESES_OBJETIVO is None else [m for m in meses_disponibles if m in MESES_OBJETIVO]
            log.info(f"  Meses en rango: {len(meses_a_procesar)}/{len(meses_disponibles)}")

            if not meses_a_procesar:
                log.info(f"  Sin datos en el rango configurado")
                return []

            #  Extraer cada mes 
            datos = []
            for mes in meses_a_procesar:
                filas = extraer_mes(driver, mes, codigo, nombre, tipo)
                if filas:
                    datos.extend(filas)
                    log.info(f"    {mes}: {len(filas)} filas OK")
                else:
                    log.debug(f"    {mes}: sin datos")

            return datos

        except TimeoutException as e:
            log.warning(f"  Timeout intento {intento}/3: {str(e)[:60]}")
            time.sleep(3)
        except Exception as e:
            log.warning(f"  Error intento {intento}/3: {type(e).__name__}: {str(e)[:80]}")
            time.sleep(3)

    log.error(f"  Fallida despues de 3 intentos: {nombre}")
    return []

# OBTENER LISTA DE ESTACIONES
def obtener_estaciones(driver, url_principal: str) -> list:
    """Lee los marcadores del mapa y retorna lista de estaciones."""
    driver.switch_to.default_content()
    driver.get(url_principal)

    print("\n" + "="*60)
    print("  Resuelve Cloudflare si aparece.")
    print("  Espera que el mapa cargue con los marcadores H y M.")
    print("="*60)
    input("\nPresiona ENTER cuando el mapa este listo...\n")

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

    estaciones = []
    vistos = set()
    for m in marcadores:
        titulo = (m.get_attribute("title") or "").strip()
        if not titulo or titulo in vistos:
            continue
        vistos.add(titulo)
        partes = titulo.split()
        estaciones.append({
            "nombre_completo": titulo,
            "codigo":  partes[-1] if len(partes) >= 1 else titulo,
            "tipo":    partes[-2] if len(partes) >= 2 else "",
        })

    log.info(f"Estaciones unicas encontradas: {len(estaciones)}")
    return estaciones

def main():
    URL = f"https://www.senamhi.gob.pe/main.php?dp={DEPARTAMENTO}&p=estaciones"
    driver = crear_driver()

    try:
        # 1. Obtener lista de estaciones
        estaciones = obtener_estaciones(driver, URL)
        if not estaciones:
            log.error("No se encontraron estaciones.")
            return

        total         = len(estaciones)
        todos_datos   = []
        estaciones_ok = 0

        # 2. Procesar cada estacion
        for idx, estacion in enumerate(estaciones, 1):
            nombre = estacion["nombre_completo"]
            log.info(f"\n[{idx}/{total}] {nombre}")

            datos = procesar_estacion(driver, estacion, URL)

            if datos:
                df = pd.DataFrame(datos).drop_duplicates()

                # Carpeta por estacion
                carpeta = Path(OUTPUT_DIR) / DEPARTAMENTO / nombre_seguro(nombre)
                carpeta.mkdir(parents=True, exist_ok=True)

                # Separar por año y guardar un CSV por año
                df["_anio"] = df["mes"].str[:4]
                for anio, grupo in df.groupby("_anio"):
                    grupo = grupo.drop(columns=["_anio"])
                    archivo = carpeta / f"{anio}.csv"
                    grupo.to_csv(archivo, index=False, encoding="utf-8-sig")
                    log.info(f"  GUARDADO: {nombre_seguro(nombre)}/{anio}.csv ({len(grupo)} filas)")

                df = df.drop(columns=["_anio"])
                todos_datos.extend(datos)
                estaciones_ok += 1
            else:
                log.info(f"  Sin datos: {nombre}")

        # 3. Consolidado final
        if todos_datos:
            df_total = pd.DataFrame(todos_datos).drop_duplicates()
            consolidado = Path(OUTPUT_DIR) / f"CONSOLIDADO_{DEPARTAMENTO}.csv"
            df_total.to_csv(consolidado, index=False, encoding="utf-8-sig")
            log.info(f"\nCONSOLIDADO guardado: {consolidado}")
            log.info(f"Total filas: {len(df_total)}")

        log.info(f"\nFIN — {estaciones_ok}/{total} estaciones con datos")

    finally:
        input("\nPresiona ENTER para cerrar el navegador...")
        driver.quit()

if __name__ == "__main__":
    main()