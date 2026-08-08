# LiterAI Review

MVP local para busqueda, persistencia y descarga reproducible de literatura cientifica.

Este repositorio contiene la parte general reutilizable:

- consultar PubMed mediante NCBI E-utilities;
- persistir resultados en SQLite con upsert por fuente e identificador externo;
- registrar corridas de busqueda y resultados;
- chequear disponibilidad de texto completo en PMC;
- descargar paquetes PMC Open Access cuando estan permitidos;
- consolidar evidencia de multiples recolectores en un indice unico;
- exportar resultados a CSV.

Los analisis especificos de dominio, como la automatizacion de pipelines CONN, viven en repos separados.

## Uso Basico

Buscar en PubMed:

```powershell
python -m literai.cli pubmed-search --query '"some term"[All Fields]' --insecure-ssl --csv data/search_results.csv
```

Tambien se puede leer una query desde un archivo:

```powershell
python -m literai.cli pubmed-search --query-file path/to/query.pubmed.txt --insecure-ssl --csv data/search_results.csv
```

Correr una estrategia YAML externa:

```powershell
python -m literai.cli run-strategy path/to/strategy.yaml --mode broad --insecure-ssl --csv data/strategy_results.csv
```

Chequear disponibilidad en PMC sobre una busqueda ya guardada:

```powershell
python -m literai.cli check-pmc --search-id 1 --insecure-ssl --csv data/pmc_availability.csv
```

O sobre la ultima busqueda de una estrategia:

```powershell
python -m literai.cli check-pmc --strategy-name my_strategy --mode broad --insecure-ssl --csv data/pmc_availability.csv
```

Descargar paquetes PMC Open Access pendientes:

```powershell
python -m literai.cli download-pmc-open-access --strategy-name my_strategy --mode broad --delay-seconds 1 --insecure-ssl
```

Exportar el Evidence Hub normalizado:

```powershell
python -m literai.cli export-evidence-index --output data/evidence_index.csv
```

Tambien puede consolidar resultados de otro recolector, por ejemplo
`scholar-search`, dentro de la misma fuente normalizada:

```powershell
python -m literai.cli export-evidence-index --scholar-master ..\scholar-search\data\conn_master_dataset.csv --output data/evidence_index.csv
```

El flag `--insecure-ssl` solo existe para entornos locales con certificados corporativos o cadenas autofirmadas. En un servidor o entorno productivo deberia usarse validacion TLS normal.

## Persistencia

El MVP usa SQLite en `data/literai.sqlite`.

- `papers`: papers normalizados por fuente e identificador externo, por ejemplo `pubmed` + `PMID`.
- `searches`: cada corrida con fuente, query, query traducida por el proveedor y cantidad reportada.
- `search_results`: relacion entre una busqueda y sus papers, con ranking y match metadata opcional.
- `full_text_links`: disponibilidad de texto completo, PMCID, licencia y URLs OA.
- `full_text_files`: paquetes descargados, ruta local, SHA-256 y tamano.
- `data/evidence_index.csv`: export normalizado unico para consumidores externos.

La clave unica `(source, source_id)` permite actualizar papers ya conocidos cuando una corrida nueva trae metadatos mas completos.

## Arquitectura

- `literai/pubmed.py`: cliente PubMed basado en NCBI E-utilities.
- `literai/pmc.py`: cliente PMC ID Converter y PMC OA Service para detectar y descargar texto completo OA.
- `literai/storage.py`: persistencia local y upserts.
- `literai/evidence.py`: consolidacion de evidencia en un indice unico con provenance.
- `literai/strategy.py`: carga estrategias YAML, traduce estrategias a queries por fuente y calcula `match_level` cuando la estrategia define reglas.
- `literai/cli.py`: interfaz de linea de comandos.

## Evidence Hub

LiterAI actua como fuente unica de evidencia para proyectos de dominio, como CONN
Automation. Los recolectores externos pueden alimentar LiterAI, pero los consumidores
no deberian leer cada recolector por separado.

```text
PubMed / PMC / scholar-search / PDFs locales
        -> LiterAI Evidence Hub
        -> data/evidence_index.csv
        -> consumidores de dominio
```

Campos principales del indice:

- `pmid`, `pmcid`, `doi`, `title`, `year`, `journal`, `abstract`;
- `sources` y `provenance`;
- `license`;
- `fulltext_status`, `fulltext_format`, `fulltext_path`;
- `xml_path`, `text_path`, `pdf_path`;
- `source_dataset`, `source_record_id`.

Los consumidores deben usar este contrato normalizado, no la estructura interna de
`data/fulltext/` ni CSV especificos de otros agentes.

La proxima evolucion natural es definir una interfaz comun de fuentes:

```python
class LiteratureSource:
    source: str
    def search(self, query: str, retmax: int) -> tuple[int, list[Paper]]:
        ...
```

Con eso se podran agregar fuentes como Crossref, Semantic Scholar, Scopus, Web of Science o repositorios institucionales manteniendo la misma base de datos.

## Notas PMC

Para PMC Open Access, LiterAI:

- convierte PMID a PMCID/DOI;
- distingue `no_pmc_record`, `pmc_available` y `pmc_open_access`;
- descarga solo paquetes OA;
- calcula SHA-256;
- evita repetir descargas ya registradas;
- descarga en serie y permite configurar pausa entre archivos.

Nota tecnica: desde el 13 de abril de 2026, NCBI movio archivos legacy de PMC Article Datasets a rutas temporales bajo `deprecated/`. El descargador intenta primero la URL reportada por PMC OA Service y luego el fallback `deprecated/`.

## Datos Locales

Los CSV, SQLite y full texts descargados quedan en `data/`, que esta ignorado por Git porque son artefactos reproducibles y pueden crecer mucho.
