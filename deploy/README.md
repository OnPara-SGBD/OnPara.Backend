# Desplegar OnPara per a la demo (Azure)

Tot el sistema en un sol servidor: Redis, PostgreSQL, l'API, la ingesta, els workers i la web, amb HTTPS.
Des de fora només es veu la web (ports 80 i 443); la resta queda tancada.

| Fitxer | Què és |
|---|---|
| `docker-compose.prod.yml` (a l'arrel) | Els serveis de producció. Només Caddy obre ports |
| `deploy/Caddyfile` | HTTPS, capçaleres de seguretat i on va cada adreça |
| `deploy/redis.prod.conf` | Redis amb contrasenya, sense port obert i sense `FLUSHALL` |
| `deploy/prepara-servidor.sh` | Tallafocs, SSH només amb clau, fail2ban, actualitzacions, swap i còpies |
| `deploy/crea-secrets.sh` | Crea `.env.prod` amb contrasenyes aleatòries (mai a GitHub) |
| `deploy/copia-seguretat.sh` | Còpia de PostgreSQL i Redis (cada nit, sola) |
| `deploy/estat.sh` | Com està tot: contenidors, Renfe, cues de Redis, memòria i disc |

## 1. Crear el servidor a Azure (portal.azure.com)

**Servidor actual de la demo** (desplegat el 3 de desembre de 2026): https://onpara-demo.belgiumcentral.cloudapp.azure.com
— Belgium Central, `Standard_D2as_v4` (2 vCPU, 8 GiB), Ubuntu 24.04, uns 0,10 $/hora (~35 $ cada dues setmanes).

### Què deixa crear la subscripció "Azure for Students"

Comprovat el desembre de 2026 amb el compte de la UdG. Si ho torneu a fer, comproveu-ho perquè pot canviar:

- **Només 5 regions**: Belgium Central, Denmark East, Germany West Central, Italy North i Poland Central.
  Spain Central, France Central o West Europe donen l'error `RequestDisallowedByAzure`.
- **Només Belgium Central té màquines de 2 vCPU** que es puguin crear: `D2as_v4`, `D2s_v4`, `D2_v4`,
  `D2ds_v4`, `D2d_v4`... A les altres quatre, totes surten com a "Tamaño no disponible".
  La `B2s` (la barata) no està disponible en cap.
- Les regions permeses es veuen a la **Cloud Shell** (icona `>_` de dalt del portal, Bash) amb:
  `az policy assignment list --disable-scope-strict-match --query "[].parameters.listOfAllowedLocations.value[]" -o tsv`

### El formulari

**Máquinas virtuales → + Crear → Máquina virtual de Azure** (no el de *Operator Nexus* ni res del Marketplace).

| Camp | Valor | Per què |
|---|---|---|
| Suscripción | Azure for Students | |
| Grupo de recursos | Nou: `onpara` | Per esborrar-ho tot d'un cop després |
| Nombre de máquina virtual | `onpara-demo` | |
| Región | **(Europe) Belgium Central** | L'única permesa amb mides de 2 vCPU (vegeu a dalt) |
| Opciones de disponibilidad | No se requiere redundancia de la infraestructura | |
| Tipo de seguridad | **Estándar** | Amb "inicio seguro" algunes mides no hi són compatibles |
| Imagen | **Ubuntu Server 24.04 LTS - x64 Gen2** | Els scripts són per a aquesta versió |
| Tamaño | **Standard_D2as_v4** (2 vCPU, 8 GiB). Si no surt: `Standard_D2s_v4` | La més barata disponible. Tot el sistema en fa servir menys d'1 GB |
| Tipo de autenticación | **Clave pública SSH** | Sense contrasenya: no es pot endevinar |
| Nombre de usuario | `onpara` | |
| Origen de clave pública SSH | Generar nuevo par de claves, nom `onpara-demo_key` | Descarrega el `.pem` i guarda'l bé |
| Puertos de entrada públicos | Permitir los puertos seleccionados: **SSH (22), HTTP (80), HTTPS (443)** | Res més |

Pestanya **Discos**: *SSD estándar*. Pestanya **Administración**: **apagado automático desactivat** (el recol·lector ha d'anar dia i nit).

**Revisar y crear → Crear** i **Descargar clave privada y crear recurso**.

## 2. El domini i l'adreça fixa

A la màquina: **Información general → Dirección IP pública** (clica-la) **→ Configuración**:
- **Asignación: Estática**: l'adreça no canvia encara que la màquina es reiniciï.
- **Etiqueta de nombre DNS**: `onpara-demo` (o el que estigui lliure). El domini serà
  `onpara-demo.belgiumcentral.cloudapp.azure.com`, gratuït. **Guardar**.

Recomanat: **Cost Management → Presupuestos → Agregar**, 50 $, amb avís al correu. Així sabreu si el crèdit s'acaba.

Un domini propi (`onpara.cat`, un subdomini gratuït de DuckDNS...) també funciona: un registre DNS **A** cap a
la IP fixa i canviar `DOMAIN=` a `.env.prod`. Caddy en demana el certificat sol.

## 3. Entrar al servidor

Des de PowerShell al teu ordinador (on hi ha el `.pem`):

```powershell
icacls .\onpara-demo_key.pem /inheritance:r /grant:r "$($env:USERNAME):(R)"
```

```powershell
ssh -i .\onpara-demo_key.pem onpara@onpara-demo.belgiumcentral.cloudapp.azure.com
```

La primera vegada pregunta *"Are you sure you want to continue connecting?"*: `yes`. Si diu
`UNPROTECTED PRIVATE KEY FILE`, torna a fer l'ordre `icacls`.

## 4. Preparar-lo i engegar OnPara (al servidor)

Els repositoris són **privats**: el servidor necessita un **token de GitHub de només lectura**.
A https://github.com/settings/personal-access-tokens/new: *Resource owner* **OnPara-SGBD**, *Expiration* 30 dies,
*Only select repositories* (els dos), *Contents*: **Read-only**, res més. Si l'organització ho demana,
un propietari l'aprova a *OnPara-SGBD → Settings → Personal access tokens → Pending requests*.

```bash
git config --global credential.helper store   # que recordi el token per als git pull
mkdir -p ~/OnPara && cd ~/OnPara
git clone https://github.com/OnPara-SGBD/OnPara.Backend.git   # Username: el teu; Password: EL TOKEN
git clone https://github.com/OnPara-SGBD/OnPara.Frontend.git
cd OnPara.Backend
sudo deploy/prepara-servidor.sh
```

Quan el token caduqui (30 dies), `git pull` fallarà: fes-ne un de nou i torna'l a posar amb `git pull`.

Quan acabi, **surt (`exit`) i torna a entrar per SSH**, i continua:

```bash
cd ~/OnPara/OnPara.Backend
deploy/crea-secrets.sh onpara-demo.belgiumcentral.cloudapp.azure.com   # el teu domini
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

`crea-secrets.sh` diu la contrasenya dels usuaris de prova (també `admin`): **apunta-la**.
La primera vegada tarda uns 10-15 minuts (construeix les imatges i baixa l'horari de Renfe).

Quan `deploy/estat.sh` digui que tot està `Up`, les dades de prova:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec api python scripts/seed_demo.py
```

Obre `https://<el teu domini>`: ha de sortir la web amb el cadenat de HTTPS.

## 5. Com treballem amb el servidor engegat

Per desenvolupar **no canvia res**: cadascú continua amb `docker-compose.yml` al seu ordinador i puja a `main`
com sempre (vegeu el README principal). El servidor és una còpia més que **només actualitza qui té accés per SSH**.

```text
 Ordinador de cadascú                 GitHub (main)               Servidor Azure
 docker-compose.yml      ── push ──►   els dos repos   ◄── pull ──  docker-compose.prod.yml
 (desenvolupament)                                                  (producció)
```

- **El servidor no s'actualitza sol.** Un `git push` no canvia res a Azure fins que algú hi fa `git pull`:
  si es puja una cosa trencada, la demo no cau.
- **Per portar els canvis al servidor** (vegeu l'ordre a la taula de sota): `git pull` dels dos repositoris i
  `up -d --build`. Docker només refà el que ha canviat. Les dades de Redis i PostgreSQL es mantenen (són a volums).
- Després, `deploy/estat.sh` i obrir la web per comprovar que tot va bé.

**Quatre coses que poden trencar el servidor encara que en local funcioni:**

1. **Un servei o una variable nova** al `docker-compose.yml` (un worker nou, per exemple) també s'ha
   d'afegir a `docker-compose.prod.yml`. Si no, al servidor no existeix.
2. **Canvis a les taules de PostgreSQL**: `init.sql` només s'executa amb la base buida, i la del servidor ja
   està plena. Des del codi amb `CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`
   (com fan els blocs 2 i 4), o avisant qui porta el servidor perquè ho apliqui.
3. **Un secret nou** (p. ex. `GOOGLE_CLIENT_ID`) no va mai al codi: s'afegeix a `.env.prod` del servidor.
4. **`main` ha de funcionar sempre**: prova-ho en local abans de pujar.

**A prop de la demo, congelar**: des de la nit abans de l'assaig, al servidor no s'hi posa res nou (encara que
a GitHub n'hi hagi). Així el que s'assaja és exactament el que es presenta.

**Donar accés a un altre membre** (per si qui porta el servidor no hi és): et passa la seva **clau pública**
(`.pub`) i l'afegeixes a `~/.ssh/authorized_keys` del servidor. Mai no es comparteix el `.pem`: cadascú la seva clau.

## 6. Durant les dues setmanes

| Què | Ordre (al servidor, a `~/OnPara/OnPara.Backend`) |
|---|---|
| Com està tot | `deploy/estat.sh` |
| Logs d'un servei | `docker compose -f docker-compose.prod.yml --env-file .env.prod logs -f --tail 50 ingest` |
| Posar-hi els canvis de GitHub | `git pull && git -C ../OnPara.Frontend pull && docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build` |
| Còpia de seguretat ara | `deploy/copia-seguretat.sh` |

Tot es torna a engegar sol si cau o si Azure reinicia la màquina. Les actualitzacions de seguretat
s'instal·len soles cada dia, sense reiniciar.

## 7. El dia de la demo

**30 minuts abans**: torna a carregar les dades de prova. Els trens de prova surten "ara" i el seu estat en
directe caduca al cap de 2 hores:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec api python scripts/seed_demo.py
```

**RedisInsight a la pantalla**, sense obrir-lo a internet: s'engega al servidor i s'hi arriba amb un túnel SSH.

Al servidor:

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod --profile eines up -d redisinsight
```

Al portàtil de la presentació (deixa aquesta finestra oberta):

```powershell
ssh -i .\onpara-demo_key.pem -L 5540:localhost:5540 onpara@onpara-demo.belgiumcentral.cloudapp.azure.com
```

I obre http://localhost:5540 al navegador del portàtil. pgAdmin funciona igual amb `pgadmin` i el port 5050.

**"Sota el capó"** (cada ordre de Redis en directe): entra a la web com a `admin` o amb el botó del compte de demo i ves a Perfil → *Sota el capó* (`/admin/redis`).

## Seguretat: què s'ha fet i per què

- **Només els ports 22, 80 i 443** al tallafocs d'Azure i al del servidor (ufw).
- **Docker se salta el tallafocs** amb els ports que publica: per això `docker-compose.prod.yml` només en
  publica a Caddy. Redis, PostgreSQL i l'API no tenen cap port a l'ordinador.
- **Redis** amb contrasenya de 48 caràcters i sense `FLUSHALL`, `FLUSHDB` ni `DEBUG`.
- **Contrasenyes aleatòries** a `.env.prod`, amb permisos 600 i fora de GitHub. Si en falta alguna, res no arrenca.
- **Sense entrar no es pot fer res** (`AUTH_DEMO_FALLBACK=false`). Els usuaris de prova tenen una contrasenya
  nova; la de GitHub (`onpara123`) no serveix. El botó "Prova-la amb el compte de demo" sí que funciona
  (entra com un viatger normal, mai com a admin).
- **HTTPS** amb certificat de Let's Encrypt, renovat sol per Caddy, i capçaleres de seguretat (HSTS, CSP, sense iframes).
- **La documentació de l'API** (`/docs`) no es publica.
- **SSH només amb clau**, sense root, i fail2ban bloqueja qui prova contrasenyes.
- **RedisInsight i pgAdmin** no s'engeguen per defecte i, si ho fan, només escolten a `127.0.0.1`.
- **Logs limitats** a 30 MB per contenidor i **còpies de seguretat** cada nit (es guarden 7 dies).

## Quan s'acabi

Per no gastar crèdit: **Resource groups → onpara → Delete resource group**. S'esborra tot (màquina, disc, IP).
