#!/usr/bin/env python3
"""Scolarite - serveur HTTP + base PostgreSQL (Neon).
Variable obligatoire : DATABASE_URL (URL de connexion Neon). Optionnel : PORT (defaut 8000).
Lancer :  python3 serveur.py"""
import json, os, re, hashlib, secrets, hmac, sys, time, unicodedata, datetime as dt, smtplib, ssl, html
from email.message import EmailMessage
import psycopg2
from psycopg2.extras import RealDictCursor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

D = os.path.dirname(os.path.abspath(__file__))
URL = os.environ.get('DATABASE_URL', '')
CL = ["CP", "CE1", "CE2", "CM1", "CM2", "6e", "5e", "4e", "3e", "2nde", "1ère", "Terminale"]  # ordre des classes
COLS = {'familles': ['code', 'nom', 'prenom', 'pere', 'mere', 'nb_enfants', 'nb_cantine', 'adresse', 'cp', 'ville', 'tel_domicile', 'tel_mere', 'tel_pere', 'email', 'dette_n1', 'total_annuel', 'mensualite', 'jour', 'mode'],
        'payeurs': ['code', 'nom', 'prenom', 'jour', 'mode', 'principal'],
        'paiements': ['code', 'mois', 'annee', 'montant', 'commentaire'],
        'acces': ['login', 'nom', 'prenom', 'email', 'actif', 'permissions'],
        'eleves': ['nom', 'prenom', 'classe', 'famille', 'actif', 'options'],
        'cantine_jours': ['eleve_id', 'famille', 'mois', 'jours', 'commentaire']}
NUM = {'nb_enfants', 'nb_cantine', 'dette_n1', 'total_annuel', 'mensualite', 'jour', 'montant', 'annee', 'actif', 'principal', 'eleve_id', 'jours'}
INTS = {'nb_enfants', 'nb_cantine', 'jour', 'annee', 'actif', 'principal', 'eleve_id', 'jours'}
NEED = {'familles': 'code', 'payeurs': 'code', 'paiements': 'code', 'acces': 'login', 'eleves': 'nom', 'cantine_jours': 'mois'}
SCH = """CREATE TABLE IF NOT EXISTS familles(id SERIAL PRIMARY KEY,code TEXT UNIQUE NOT NULL,nom TEXT,prenom TEXT,nb_enfants INT DEFAULT 1,mensualite DOUBLE PRECISION DEFAULT 0,total_annuel DOUBLE PRECISION,jour INT,mode TEXT);
CREATE TABLE IF NOT EXISTS payeurs(id SERIAL PRIMARY KEY,code TEXT NOT NULL,nom TEXT,prenom TEXT,jour INT,mode TEXT,principal INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS paiements(id SERIAL PRIMARY KEY,code TEXT NOT NULL,mois TEXT,montant DOUBLE PRECISION,commentaire TEXT);
CREATE TABLE IF NOT EXISTS acces(id SERIAL PRIMARY KEY,login TEXT UNIQUE NOT NULL,pw TEXT NOT NULL,role TEXT DEFAULT 'eleve',nom TEXT,prenom TEXT,classe TEXT,classe_prec TEXT,annee INT,redouble INT DEFAULT 0,famille TEXT,actif INT DEFAULT 1,defaut INT DEFAULT 0,permissions JSONB);
CREATE TABLE IF NOT EXISTS eleves(id SERIAL PRIMARY KEY,nom TEXT,prenom TEXT,classe TEXT,classe_prec TEXT,annee INT,redouble INT DEFAULT 0,famille TEXT,actif INT DEFAULT 1,options JSONB DEFAULT '{}'::jsonb);
CREATE TABLE IF NOT EXISTS parametres_scolaires(id SERIAL PRIMARY KEY, type TEXT NOT NULL, nom TEXT NOT NULL, cle TEXT NOT NULL UNIQUE, actif INT DEFAULT 1, tarif DOUBLE PRECISION DEFAULT 0, periodicite TEXT DEFAULT 'mois', nb_jours INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS cantine_jours(id SERIAL PRIMARY KEY, eleve_id INT, famille TEXT NOT NULL, mois TEXT NOT NULL, jours INT DEFAULT 0, commentaire TEXT);
CREATE TABLE IF NOT EXISTS ajustements_mois(id SERIAL PRIMARY KEY, code TEXT NOT NULL, annee INT NOT NULL, mois TEXT NOT NULL, montant DOUBLE PRECISION, commentaire TEXT DEFAULT '', UNIQUE(code,annee,mois));
CREATE TABLE IF NOT EXISTS cantine_paiements(id SERIAL PRIMARY KEY, code TEXT NOT NULL, mois TEXT NOT NULL, annee INT NOT NULL, montant DOUBLE PRECISION NOT NULL, date_paiement DATE, mode TEXT DEFAULT '', commentaire TEXT DEFAULT '', created_at TIMESTAMPTZ DEFAULT NOW(), annule BOOLEAN NOT NULL DEFAULT FALSE, annule_le TIMESTAMPTZ, motif_annulation TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS cantine_montants(id SERIAL PRIMARY KEY, code TEXT NOT NULL, mois TEXT NOT NULL, annee INT NOT NULL, montant DOUBLE PRECISION, UNIQUE(code,annee,mois));"""
SES = {}


class Conn:
    def __init__(s): s.c = psycopg2.connect(URL, connect_timeout=15); s.c.set_client_encoding('UTF8')

    def execute(s, q, a=()):
        cur = s.c.cursor(cursor_factory=RealDictCursor); cur.execute(q.replace('?', '%s'), a); return cur

    def commit(s): s.c.commit()
    def rollback(s): s.c.rollback()
    def close(s): s.c.close()


def db(): return Conn()


def hp(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt + '$' + hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 60000).hex()


def ck(pw, h):
    return hmac.compare_digest(hp(pw, h.split('$')[0]), h)


def sy():  # annee scolaire en cours : bascule le 1er septembre
    t = dt.date.today(); return t.year if t.month >= 9 else t.year - 1


def slug(s):
    return re.sub(r'[^a-z0-9]', '', unicodedata.normalize('NFD', (s or '').lower()).encode('ascii', 'ignore').decode())


def promote(c):
    """Passage automatique en classe superieure a chaque nouvelle annee scolaire (1er septembre)."""
    y = sy()
    for r in c.execute("SELECT id,classe,annee FROM eleves WHERE annee<?", (y,)).fetchall():
        if r['classe'] in CL:
            i, k = CL.index(r['classe']), y - r['annee']; n = i + k
            c.execute("UPDATE eleves SET classe=?,classe_prec=?,annee=? WHERE id=?",
                      (CL[n] if n < len(CL) else 'Sorti', CL[min(n - 1, len(CL) - 1)], y, r['id']))
        else:
            c.execute("UPDATE eleves SET annee=? WHERE id=?", (y, r['id']))
    c.commit()


def save(c, t, d, id=None):
    r = {k: (d[k].strip() if isinstance(d[k], str) else d[k]) for k in COLS[t] if k in d}
    if t == 'eleves':
        opts = d.get('options', {})
        if isinstance(opts, str):
            try: opts = json.loads(opts)
            except Exception: opts = {}
        r['options'] = json.dumps(opts or {}, ensure_ascii=False)
    for k in NUM & r.keys():
        if r[k] in ('', None): r[k] = None
        else:
            try:
                r[k] = float(str(r[k]).replace(',', '.'))
                r[k] = int(r[k]) if k in INTS else r[k]
            except ValueError:
                raise ValueError(k + ' invalide')

    if t == 'paiements' and r.get('annee') in (None, ''):
        r['annee'] = dt.date.today().year

    if t == 'familles':
        if id is None and not r.get('code'):
            c.execute("SELECT pg_advisory_xact_lock(72419031)")
            n = c.execute("SELECT COALESCE(MAX(CAST(SUBSTRING(code FROM '[0-9]+') AS INT)),0)+1 AS n FROM familles WHERE code ~ '^F[0-9]+$'").fetchone()['n']
            r['code'] = 'F%03d' % n
        if id is None:
            if not (r.get('nom') or r.get('prenom')): raise ValueError('nom ou prenom requis')
            if r.get('nb_enfants') is None: r['nb_enfants'] = 0
        # Compatibilite avec les anciennes donnees : ancienne mensualite par enfant.
        if r.get('total_annuel') is not None:
            r['mensualite'] = float(r['total_annuel']) / 12
        elif id is None and r.get('mensualite') is not None:
            r['total_annuel'] = float(r['mensualite']) * 12 * (r.get('nb_enfants') or 1)
            r['mensualite'] = float(r['total_annuel']) / 12
        elif id is not None and r.get('mensualite') is not None and r.get('total_annuel') is None:
            r['total_annuel'] = float(r['mensualite']) * 12 * (r.get('nb_enfants') or 1)
            r['mensualite'] = float(r['total_annuel']) / 12
        if r.get('total_annuel') is None:
            raise ValueError('Total annuel requis')
        if float(r['total_annuel']) < 0:
            raise ValueError('Le total annuel ne peut pas être négatif')

    old_family = None
    if t == 'eleves' and id is not None:
        old = c.execute('SELECT famille FROM eleves WHERE id=?', (id,)).fetchone()
        old_family = old['famille'] if old else None

    if t == 'payeurs':
        if not c.execute('SELECT 1 FROM familles WHERE code=?', (r.get('code'),)).fetchone():
            raise ValueError('Code famille inconnu')
        if not (r.get('nom') or r.get('prenom')): raise ValueError('Nom ou prénom du payeur requis')
        if id is None: r.setdefault('principal', 0)

    if t == 'acces':
        perms = d.get('permissions')
        if perms is not None:
            allowed_tabs = {'dash','fam','eleves','cantine','suivi','mois','acces'}
            if not isinstance(perms, dict) or set(perms) - allowed_tabs or any(v not in ('none','view','edit') for v in perms.values()):
                raise ValueError('Droits d’accès invalides')
            r['permissions'] = json.dumps(perms, ensure_ascii=False)
        email = str(r.get('email') or '').strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise ValueError('Adresse e-mail valide obligatoire pour chaque administrateur')
        r['email'] = email
        if id is None:
            duplicate = c.execute("SELECT id FROM acces WHERE role='admin' AND LOWER(email)=LOWER(?)", (email,)).fetchone()
        else:
            duplicate = c.execute("SELECT id FROM acces WHERE role='admin' AND LOWER(email)=LOWER(?) AND id<>?", (email, id)).fetchone()
        if duplicate:
            raise ValueError('Cette adresse e-mail est deja utilisee par un autre administrateur')
        pw = d.get('password') or ''
        if id is None or pw:
            if len(pw) < 6: raise ValueError('Mot de passe : 6 caracteres minimum')
            r['pw'] = hp(pw); r['role'] = 'admin'
            if id is not None: r['defaut'] = 0
        if id is None: r['annee'] = sy()
    if t == 'eleves':
        if id is None:
            if not (r.get('nom') or r.get('prenom')): raise ValueError('nom ou prenom requis')
            r.setdefault('nom', ''); r['annee'] = sy()
        else:
            o = c.execute('SELECT classe FROM eleves WHERE id=?', (id,)).fetchone()
            if o and 'classe' in r and r['classe'] != o['classe']: r['annee'] = sy()
        if r.get('famille') and not c.execute('SELECT 1 FROM familles WHERE code=?', (r['famille'],)).fetchone():
            raise ValueError('Code famille inconnu')

    if t == 'cantine_jours':
        if id is None or 'mois' in r:
            if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', str(r.get('mois') or '')):
                raise ValueError('Mois invalide (format AAAA-MM)')
        if id is None and not r.get('jours'):
            raise ValueError('Nombre de jours requis (différent de 0)')
        if r.get('jours') is not None and abs(r['jours']) > 31:
            raise ValueError('Entre -31 et 31 jours par mois')
        if r.get('eleve_id'):
            e = c.execute('SELECT famille FROM eleves WHERE id=?', (r['eleve_id'],)).fetchone()
            if not e: raise ValueError('Élève inconnu')
            if e['famille']: r['famille'] = e['famille']
        if id is None and not c.execute('SELECT 1 FROM familles WHERE code=?', (r.get('famille'),)).fetchone():
            raise ValueError('Code famille inconnu')

    if t != 'eleves' and (id is None or NEED[t] in r) and not r.get(NEED[t]):
        raise ValueError(NEED[t] + ' requis')
    if id is None:
        c.execute(f"INSERT INTO {t}({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))
    else:
        c.execute(f"UPDATE {t} SET {','.join(k + '=?' for k in r)} WHERE id=?", [*r.values(), id])

    if t == 'eleves':
        for code_famille in {old_family, r.get('famille')}:
            if code_famille:
                c.execute("UPDATE familles SET nb_enfants=(SELECT COUNT(*) FROM eleves WHERE famille=? AND actif=1) WHERE code=?",
                          (code_famille, code_famille))

    if t == 'familles':
        code = r.get('code')
        if id is not None and not code:
            old = c.execute('SELECT code FROM familles WHERE id=?', (id,)).fetchone()
            code = old['code'] if old else None
        if id is None:
            c.execute("INSERT INTO payeurs(code,nom,prenom,jour,mode,principal) VALUES(?,?,?,?,?,1)",
                      (code, r.get('nom'), r.get('pere') or r.get('prenom'), r.get('jour'), r.get('mode')))
        else:
            c.execute("UPDATE payeurs SET nom=?,prenom=?,jour=?,mode=? WHERE code=? AND principal=1",
                      (r.get('nom'), r.get('pere') or r.get('prenom'), r.get('jour'), r.get('mode'), code))
        return code
    return None


def _config_tarif(value):
    try:
        n = float(str(value if value is not None else 0).replace(',', '.'))
    except (TypeError, ValueError):
        raise ValueError('Tarif invalide')
    if n < 0 or n > 1000000:
        raise ValueError('Le tarif doit être compris entre 0 et 1 000 000 €')
    return n


def _config_jours(value, periodicite):
    if periodicite != 'jour':
        return 0
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError('Nombre de jours invalide')
    if n < 1 or n > 31:
        raise ValueError('Le nombre de jours doit être compris entre 1 et 31')
    return n


def init():
    c = db(); c.execute(SCH)

    c.execute("ALTER TABLE cantine_montants ALTER COLUMN montant DROP NOT NULL")
    c.execute("ALTER TABLE cantine_montants ADD COLUMN IF NOT EXISTS commentaire TEXT DEFAULT ''")
    c.execute("ALTER TABLE cantine_paiements ADD COLUMN IF NOT EXISTS annule BOOLEAN NOT NULL DEFAULT FALSE")
    c.execute("ALTER TABLE cantine_paiements ADD COLUMN IF NOT EXISTS annule_le TIMESTAMPTZ")
    c.execute("ALTER TABLE cantine_paiements ADD COLUMN IF NOT EXISTS motif_annulation TEXT DEFAULT ''")

    # Recuperation de mot de passe et adresse email des administrateurs.
    c.execute("ALTER TABLE acces ADD COLUMN IF NOT EXISTS email TEXT")
    c.execute("ALTER TABLE acces ADD COLUMN IF NOT EXISTS permissions JSONB")
    c.execute("ALTER TABLE acces ADD COLUMN IF NOT EXISTS reset_token_hash TEXT")
    c.execute("ALTER TABLE acces ADD COLUMN IF NOT EXISTS reset_expires TIMESTAMPTZ")
    c.execute("ALTER TABLE acces ADD COLUMN IF NOT EXISTS reset_requested_at TIMESTAMPTZ")

    # Tarification des options (migration additive, sans perte de donnees).
    c.execute("ALTER TABLE parametres_scolaires ADD COLUMN IF NOT EXISTS tarif DOUBLE PRECISION DEFAULT 0")
    c.execute("ALTER TABLE parametres_scolaires ADD COLUMN IF NOT EXISTS periodicite TEXT DEFAULT 'mois'")
    c.execute("ALTER TABLE parametres_scolaires ADD COLUMN IF NOT EXISTS nb_jours INT DEFAULT 0")
    c.execute("UPDATE parametres_scolaires SET tarif=0 WHERE tarif IS NULL")
    c.execute("UPDATE parametres_scolaires SET periodicite='mois' WHERE periodicite IS NULL OR periodicite NOT IN ('mois','jour','ouvres')")
    c.execute("UPDATE parametres_scolaires SET nb_jours=0 WHERE nb_jours IS NULL")
    # Coordonnees des familles, cantine familiale et dette de l'annee precedente.
    for col, typ in [('pere','TEXT'),('mere','TEXT'),('nb_cantine','INT DEFAULT 0'),('adresse','TEXT'),('cp','TEXT'),('ville','TEXT'),('tel_domicile','TEXT'),('tel_mere','TEXT'),('tel_pere','TEXT'),('email','TEXT'),('dette_n1','DOUBLE PRECISION DEFAULT 0')]:
        c.execute(f"ALTER TABLE familles ADD COLUMN IF NOT EXISTS {col} {typ}")
    c.execute("UPDATE familles SET nb_cantine=0 WHERE nb_cantine IS NULL")
    c.execute("UPDATE familles SET dette_n1=0 WHERE dette_n1 IS NULL")
    # Année civile associée à chaque paiement pour distinguer les exercices.
    c.execute("ALTER TABLE paiements ADD COLUMN IF NOT EXISTS annee INT")
    c.execute("UPDATE paiements SET annee=? WHERE annee IS NULL", (dt.date.today().year,))
    # Migration sans perte : ajoute les options aux eleves deja existants.
    c.execute("ALTER TABLE eleves ADD COLUMN IF NOT EXISTS options JSONB DEFAULT '{}'::jsonb")
    c.execute("UPDATE eleves SET options='{}'::jsonb WHERE options IS NULL")
    # Migration sans perte : l'ancien total etait mensualite x 12 x nombre d'enfants.
    c.execute("ALTER TABLE familles ADD COLUMN IF NOT EXISTS total_annuel DOUBLE PRECISION")
    c.execute("UPDATE familles SET total_annuel=COALESCE(mensualite,0)*12*GREATEST(COALESCE(nb_enfants,1),1) WHERE total_annuel IS NULL")
    c.execute("UPDATE familles SET mensualite=total_annuel/12 WHERE total_annuel IS NOT NULL")
    # Configuration initiale : classes et option Cantine, sans doublons.
    for nom in CL:
        cle = slug(nom)
        c.execute(
            "INSERT INTO parametres_scolaires(type,nom,cle,actif) VALUES('classe',?,?,1) "
            "ON CONFLICT(cle) DO NOTHING", (nom, cle)
        )
    c.execute(
        "INSERT INTO parametres_scolaires(type,nom,cle,actif) VALUES('option','Cantine','cantine',1) "
        "ON CONFLICT(cle) DO NOTHING"
    )
    # Adresse de recuperation du compte administrateur historique, si elle n'est pas encore renseignee.
    c.execute("UPDATE acces SET email='psysudparis@gmail.com' WHERE role='admin' AND email IS NULL")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS acces_admin_email_unique ON acces(LOWER(email)) WHERE role='admin' AND email IS NOT NULL")
    # Chaque famille existante conserve son responsable actuel comme payeur principal.
    c.execute("""INSERT INTO payeurs(code,nom,prenom,jour,mode,principal)
                 SELECT f.code,f.nom,f.prenom,f.jour,f.mode,1 FROM familles f
                 WHERE NOT EXISTS (SELECT 1 FROM payeurs p WHERE p.code=f.code)""")
    if not c.execute("SELECT 1 FROM acces WHERE role='admin'").fetchone():
        c.execute("INSERT INTO acces(login,pw,role,nom,email,annee,defaut) VALUES('admin',?,'admin','Administrateur','psysudparis@gmail.com',?,1)", (hp('admin1234'), sy()))
        print("Compte administrateur cree : admin / admin1234  (a changer des la 1ere connexion)")
    for r in c.execute("SELECT * FROM acces WHERE role='eleve'").fetchall():  # anciens comptes eleves -> fiches eleves
        c.execute('INSERT INTO eleves(nom,prenom,classe,classe_prec,annee,redouble,famille,actif) VALUES(?,?,?,?,?,?,?,?)',
                  (r['nom'], r['prenom'], r['classe'], r['classe_prec'], r['annee'], r['redouble'], r['famille'], r['actif']))
    c.execute("DELETE FROM acces WHERE role='eleve'")
    sd = os.path.join(D, 'seed.json')
    if os.path.exists(sd) and not c.execute('SELECT 1 FROM familles').fetchone():
        s = json.load(open(sd, encoding='utf-8'))
        for t in ('familles', 'paiements'):
            for r in s[t]: save(c, t, r)
    promote(c); c.commit(); c.close()


def send_reset_email(to_email, reset_url):
    """Envoie un lien de reinitialisation via un serveur SMTP configure dans Render."""
    host = os.environ.get('SMTP_HOST', '').strip()
    user = os.environ.get('SMTP_USER', '').strip()
    password = os.environ.get('SMTP_PASSWORD', '')
    sender = os.environ.get('MAIL_FROM', user).strip()
    port = int(os.environ.get('SMTP_PORT', '587'))
    if not all((host, user, password, sender)):
        raise RuntimeError('Service e-mail non configure')
    msg = EmailMessage()
    msg['Subject'] = 'Reinitialisation de votre mot de passe - Gestion scolaire'
    msg['From'] = sender
    msg['To'] = to_email
    msg.set_content('Vous avez demande la reinitialisation de votre mot de passe. Ce lien est valable 30 minutes et ne peut etre utilise qu’une seule fois :\n\n' + reset_url + '\n\nSi vous n’etes pas a l’origine de cette demande, ignorez ce message.')
    msg.add_alternative(
        '<p>Vous avez demande la reinitialisation de votre mot de passe.</p>'
        '<p><a href="' + html.escape(reset_url, quote=True) + '">Choisir un nouveau mot de passe</a></p>'
        '<p>Ce lien est valable 30 minutes et ne peut etre utilise qu’une seule fois.</p>'
        '<p>Si vous n’etes pas a l’origine de cette demande, ignorez ce message.</p>',
        subtype='html')
    context = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=20) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        server.login(user, password)
        server.send_message(msg)


class H(BaseHTTPRequestHandler):
    def log_message(s, *a): pass

    def out(s, code, obj, ct='application/json', hdr=()):
        b = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        s.send_response(code); s.send_header('Content-Type', ct + '; charset=utf-8'); s.send_header('Content-Length', str(len(b)))
        s.send_header('Cache-Control', 'no-store'); s.send_header('X-Content-Type-Options', 'nosniff')
        for h in hdr: s.send_header(*h)
        s.end_headers(); s.wfile.write(b)

    def sid(s):
        m = re.search(r'sid=([\w-]+)', s.headers.get('Cookie', '')); return m and m.group(1)

    def user(s, c):
        e = SES.get(s.sid())
        if not e or e[1] < time.time(): return None
        return c.execute('SELECT * FROM acces WHERE id=? AND actif=1', (e[0],)).fetchone()

    def do_GET(s): s.go('GET')
    def do_POST(s): s.go('POST')
    def do_PUT(s): s.go('PUT')
    def do_DELETE(s): s.go('DELETE')

    def go(s, m):
        c = db()
        try:
            s.route(m, c); c.commit()
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e: c.rollback(); s.out(400, {'error': str(e)})
        except psycopg2.IntegrityError: c.rollback(); s.out(409, {'error': 'Deja utilise (identifiant, adresse e-mail ou code en double)'})
        except RuntimeError as e: c.rollback(); s.out(503, {'error': str(e)})
        finally: c.close()

    def route(s, m, c):
        p = s.path.split('?')[0].strip('/').split('/')
        if m == 'GET' and p == ['']:
            return s.out(200, open(os.path.join(D, 'index.html'), 'rb').read(), 'text/html')
        if p[0] != 'api': return s.out(404, {'error': 'introuvable'})
        p = p[1:]
        b = json.loads(s.rfile.read(int(s.headers.get('Content-Length') or 0)) or b'{}') if m in ('POST', 'PUT') else {}
        if p == ['login'] and m == 'POST':
            u = c.execute('SELECT * FROM acces WHERE login=? AND actif=1', (str(b.get('login', '')).strip(),)).fetchone()
            if not u or not ck(str(b.get('password', '')), u['pw']):
                time.sleep(.5); return s.out(401, {'error': 'Identifiant ou mot de passe incorrect'})
            t = secrets.token_urlsafe(24); SES[t] = (u['id'], time.time() + 8 * 3600)
            return s.out(200, {'ok': 1}, hdr=[('Set-Cookie', f'sid={t}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800' + ('; Secure' if s.headers.get('X-Forwarded-Proto') == 'https' else ''))])
        if p == ['forgot-password'] and m == 'POST':
            email = str(b.get('email', '')).strip().lower()
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                raise ValueError('Adresse e-mail invalide')
            account = c.execute("SELECT id,email FROM acces WHERE role='admin' AND actif=1 AND LOWER(email)=LOWER(?)", (email,)).fetchone()
            # Meme reponse pour une adresse connue ou inconnue afin de ne pas reveler les comptes.
            if account:
                recent = c.execute("SELECT 1 FROM acces WHERE id=? AND reset_requested_at>NOW()-INTERVAL '60 seconds'", (account['id'],)).fetchone()
                if not recent:
                    token = secrets.token_urlsafe(32)
                    token_hash = hashlib.sha256(token.encode()).hexdigest()
                    c.execute("UPDATE acces SET reset_token_hash=?,reset_expires=NOW()+INTERVAL '30 minutes',reset_requested_at=NOW() WHERE id=?", (token_hash, account['id']))
                    base = os.environ.get('APP_URL', 'https://gestion-l-ves-cole.onrender.com').rstrip('/')
                    try:
                        send_reset_email(account['email'], base + '/?reset=' + token)
                    except Exception:
                        c.execute("UPDATE acces SET reset_token_hash=NULL,reset_expires=NULL WHERE id=?", (account['id'],))
                        raise RuntimeError('L’envoi du courriel est indisponible. Verifiez la configuration e-mail du serveur.')
            return s.out(200, {'ok': 1, 'message': 'Si cette adresse correspond a un compte administrateur, un lien de reinitialisation vient d’etre envoye.'})
        if p == ['reset-password'] and m == 'POST':
            token = str(b.get('token', ''))
            pw = str(b.get('password', ''))
            if len(pw) < 6: raise ValueError('Mot de passe : 6 caracteres minimum')
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            changed = c.execute("UPDATE acces SET pw=?,defaut=0,reset_token_hash=NULL,reset_expires=NULL,reset_requested_at=NULL WHERE reset_token_hash=? AND reset_expires>NOW() AND actif=1 AND role='admin' RETURNING id", (hp(pw), token_hash)).fetchone()
            if not changed: raise ValueError('Ce lien est invalide ou a expire. Demandez un nouveau lien.')
            for key, value in list(SES.items()):
                if value[0] == changed['id']: SES.pop(key, None)
            return s.out(200, {'ok': 1, 'message': 'Mot de passe reinitialise. Vous pouvez vous connecter.'})
        u = s.user(c)
        if not u: return s.out(401, {'error': 'Connexion requise'})
        if p == ['logout']:
            SES.pop(s.sid(), None); return s.out(200, {'ok': 1}, hdr=[('Set-Cookie', 'sid=; Max-Age=0; Path=/')])
        promote(c)
        u = s.user(c)
        if p == ['me']:
            r = {k: u[k] for k in ('id', 'login', 'role', 'nom', 'prenom', 'defaut')}
            raw = u['permissions'] if 'permissions' in u.keys() else None
            try: rights = (json.loads(raw) if isinstance(raw, str) else raw) if raw else None
            except Exception: rights = None
            r.update(annee=sy(), permissions=rights)
            r['classes'] = [x['nom'] for x in c.execute("SELECT nom FROM parametres_scolaires WHERE type='classe' AND actif=1 ORDER BY id").fetchall()]
            r['options_eleves'] = [dict(x) for x in c.execute("SELECT nom,cle FROM parametres_scolaires WHERE type='option' AND actif=1 ORDER BY id").fetchall()]
            return s.out(200, r)
        # Droits par onglet : le contrôle est fait côté serveur, pas seulement dans l'interface.
        raw_rights = u['permissions'] if 'permissions' in u.keys() else None
        try: rights = (json.loads(raw_rights) if isinstance(raw_rights, str) else raw_rights) if raw_rights else None
        except Exception: rights = None
        if rights is not None:
            resource = p[0] if p else ''
            tab = {'familles':'fam','payeurs':'fam','eleves':'eleves','cantine_jours':'cantine','cantine-paiements':'cantine','cantine-montants':'cantine',
                   'paiements':'suivi','import-paiements':'suivi','ajustements-mois':'mois'}.get(resource)
            if resource == 'acces':
                tab = 'acces'
            elif resource == 'configuration' and m != 'GET':
                tab = 'acces'

            if tab:
                level = rights.get(tab, 'none')
                if level == 'none':
                    return s.out(403, {'error':'Vous n’avez pas accès à cet onglet'})
                if m != 'GET' and level != 'edit':
                    return s.out(403, {'error':'Accès en lecture seule : modification interdite'})
        if p == ['import-paiements'] and m == 'POST':
            if not isinstance(b, dict) or not isinstance(b.get('lignes'), list):
                raise ValueError('Liste de paiements invalide')
            lignes = b['lignes']
            if not lignes or len(lignes) > 5000:
                raise ValueError('Import vide ou supérieur à 5000 paiements')
            autorises = {'Janvier','Février','Mars','Avril','Mai','Juin','Juillet','Août','Septembre','Octobre','Novembre','Décembre'}
            remplacer = bool(b.get('remplacer_mois'))
            prepares = []
            vus = set()
            from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
            for n, ligne in enumerate(lignes, 1):
                try:
                    code = str(ligne['code']).strip()
                    mois = str(ligne['mois']).strip()
                    annee = int(ligne['annee'])
                    montant = Decimal(str(ligne['montant']).replace(',', '.'))
                    if not montant.is_finite() or montant < 0 or montant > 10000000 or (montant == 0 and not remplacer): raise ValueError()
                    montant = float(montant.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                    if not code or mois not in autorises or not 2000 <= annee <= 2100: raise ValueError()
                except (KeyError, ValueError, TypeError, InvalidOperation):
                    raise ValueError(f'Ligne {n} invalide')
                key = (code, mois, annee)
                if key in vus: raise ValueError(f'Doublon dans le fichier : {code} {mois} {annee}')
                vus.add(key)
                prepares.append((code, mois, annee, montant, str(ligne.get('commentaire') or '')[:500]))
            c.execute('SELECT pg_advisory_xact_lock(72419032)')
            codes = {r['code'] for r in c.execute('SELECT code FROM familles').fetchall()}
            for code, mois, annee, montant, commentaire in prepares:
                if code not in codes: raise ValueError('Famille inconnue : ' + code)
                if not remplacer and c.execute('SELECT 1 FROM paiements WHERE code=? AND mois=? AND annee=? LIMIT 1', (code, mois, annee)).fetchone():
                    raise ValueError(f'Paiement déjà existant : {code} {mois} {annee}. Aucun paiement importé.')
            for code, mois, annee, montant, commentaire in prepares:
                if remplacer:
                    c.execute('DELETE FROM paiements WHERE code=? AND mois=? AND annee=?', (code, mois, annee))
                if montant > 0:
                    c.execute('INSERT INTO paiements(code,mois,annee,montant,commentaire) VALUES(?,?,?,?,?)', (code,mois,annee,montant,commentaire))
            return s.out(200, {'ok':1,'importes':len(prepares)})
        if p == ['password'] and m == 'PUT':
            if not ck(str(b.get('ancien', '')), u['pw']): raise ValueError('Ancien mot de passe incorrect')
            if len(str(b.get('nouveau', ''))) < 6: raise ValueError('6 caracteres minimum')
            c.execute('UPDATE acces SET pw=?,defaut=0 WHERE id=?', (hp(b['nouveau']), u['id'])); return s.out(200, {'ok': 1})
        if u['role'] != 'admin': return s.out(403, {'error': 'Reserve a l\'administrateur'})
        if p == ['ajustements-mois'] and m == 'GET':
            return s.out(200, [dict(x) for x in c.execute(
                'SELECT code,annee,mois,montant,commentaire FROM ajustements_mois ORDER BY annee,mois,code'
            ).fetchall()])
        if p == ['ajustements-mois'] and m == 'POST':
            code = str(b.get('code') or '').strip()
            mois = str(b.get('mois') or '').strip()
            try:
                annee = int(b.get('annee'))
                montant = None if b.get('montant') in (None, '') else round(float(str(b.get('montant')).replace(',', '.')), 2)
            except (TypeError, ValueError):
                raise ValueError('Année ou montant invalide')
            commentaire = str(b.get('commentaire') or '')[:500]
            autorises = {'Janvier','Février','Mars','Avril','Mai','Juin','Juillet','Août','Septembre','Octobre','Novembre','Décembre'}
            if not c.execute('SELECT 1 FROM familles WHERE code=?', (code,)).fetchone(): raise ValueError('Famille inconnue')
            if (mois not in autorises and mois != 'Commentaire annuel') or not 2000 <= annee <= 2100: raise ValueError('Mois ou année invalide')
            if montant is not None and (montant < 0 or montant > 10000000): raise ValueError('Montant invalide')
            c.execute("""INSERT INTO ajustements_mois(code,annee,mois,montant,commentaire)
                         VALUES(?,?,?,?,?) ON CONFLICT(code,annee,mois)
                         DO UPDATE SET montant=EXCLUDED.montant,commentaire=EXCLUDED.commentaire""",
                      (code,annee,mois,montant,commentaire))
            return s.out(200, {'ok':1})
        if p == ['ajustements-mois','import'] and m == 'POST':
            lignes = b.get('lignes') if isinstance(b, dict) else None
            commentaires_annuels_uniquement = isinstance(b, dict) and b.get('commentaires_annuels_uniquement') is True
            if not isinstance(lignes, list) or not lignes or len(lignes) > 5000:
                raise ValueError('Fichier vide ou supérieur à 5000 lignes')
            if commentaires_annuels_uniquement:
                prepares_annuels=[]; vus_annuels=set()
                for n, ligne in enumerate(lignes,1):
                    try:
                        code=str(ligne['code']).strip(); annee=int(ligne['annee'])
                        commentaire=str(ligne.get('commentaire_annuel') or '')[:1000]
                        if not code or not 2000<=annee<=2100: raise ValueError()
                    except (KeyError,ValueError,TypeError):
                        raise ValueError(f'Ligne {n} invalide')
                    cle=(code,annee)
                    if cle in vus_annuels: raise ValueError(f'Doublon dans le fichier : {code} {annee}')
                    vus_annuels.add(cle); prepares_annuels.append((code,annee,commentaire))
                codes={x['code'] for x in c.execute('SELECT code FROM familles').fetchall()}
                for code,annee,commentaire in prepares_annuels:
                    if code not in codes: raise ValueError('Famille inconnue : '+code)
                for code,annee,commentaire in prepares_annuels:
                    c.execute("""INSERT INTO ajustements_mois(code,annee,mois,montant,commentaire)
                                 VALUES(?,?, 'Commentaire annuel', NULL, ?)
                                 ON CONFLICT(code,annee,mois)
                                 DO UPDATE SET commentaire=EXCLUDED.commentaire""", (code,annee,commentaire))
                return s.out(200, {'ok':1,'importes':len(prepares_annuels)})
            autorises = {'Janvier','Février','Mars','Avril','Mai','Juin','Juillet','Août','Septembre','Octobre','Novembre','Décembre'}
            vus=set(); prepares=[]; commentaires_annuels={}
            for n, ligne in enumerate(lignes,1):
                try:
                    code=str(ligne['code']).strip(); annee=int(ligne['annee']); mois=str(ligne['mois']).strip()
                    raw=ligne.get('montant')
                    montant=None if raw in (None,'') else round(float(str(raw).replace(',','.')),2)
                    commentaire=str(ligne.get('commentaire') or '')[:500]
                    if not code or mois not in autorises or not 2000<=annee<=2100 or (montant is not None and (not __import__('math').isfinite(montant) or montant<0 or montant>10000000)): raise ValueError()
                    annuel=str(ligne.get('commentaire_annuel') or '')[:1000]
                except (KeyError,ValueError,TypeError):
                    raise ValueError(f'Ligne {n} invalide')
                key=(code,annee,mois)
                if key in vus: raise ValueError(f'Doublon dans le fichier : {code} {mois} {annee}')
                vus.add(key); prepares.append((code,annee,mois,montant,commentaire))
                if annuel.strip(): commentaires_annuels[(code,annee)]=annuel
            codes={x['code'] for x in c.execute('SELECT code FROM familles').fetchall()}
            for code,annee,mois,montant,commentaire in prepares:
                if code not in codes: raise ValueError('Famille inconnue : '+code)
            for code,annee,mois,montant,commentaire in prepares:
                c.execute("""INSERT INTO ajustements_mois(code,annee,mois,montant,commentaire)
                             VALUES(?,?,?,?,?) ON CONFLICT(code,annee,mois)
                             DO UPDATE SET montant=EXCLUDED.montant,commentaire=EXCLUDED.commentaire""",
                          (code,annee,mois,montant,commentaire))
            for (code,annee),commentaire in commentaires_annuels.items():
                c.execute("""INSERT INTO ajustements_mois(code,annee,mois,montant,commentaire)
                             VALUES(?,?, 'Commentaire annuel', NULL, ?)
                             ON CONFLICT(code,annee,mois)
                             DO UPDATE SET commentaire=EXCLUDED.commentaire""", (code,annee,commentaire))
            return s.out(200, {'ok':1,'importes':len(prepares),'commentaires_annuels':len(commentaires_annuels)})
        # Configuration des classes et options des eleves.
        if p == ['configuration'] and m == 'GET':
            classes = [dict(x) for x in c.execute(
                "SELECT id,nom FROM parametres_scolaires WHERE type='classe' AND actif=1 ORDER BY id"
            ).fetchall()]
            options = [dict(x) for x in c.execute(
                "SELECT id,nom,cle,tarif,periodicite,nb_jours FROM parametres_scolaires WHERE type='option' AND actif=1 ORDER BY id"
            ).fetchall()]
            return s.out(200, {'classes': classes, 'options': options})

        if len(p) == 2 and p[0] == 'configuration' and p[1] in ('classes', 'options') and m == 'POST':
            nom = str(b.get('nom', '')).strip()
            if not nom:
                raise ValueError('Le nom est obligatoire')
            if len(nom) > 60:
                raise ValueError('Le nom est trop long (60 caracteres maximum)')
            typ = 'classe' if p[1] == 'classes' else 'option'
            cle = slug(nom)
            if not cle:
                raise ValueError('Nom invalide')
            if c.execute("SELECT 1 FROM parametres_scolaires WHERE cle=? AND actif=1", (cle,)).fetchone():
                raise ValueError('Cette classe ou option existe deja')
            if typ == 'option':
                tarif = _config_tarif(b.get('tarif', 0))
                periodicite = str(b.get('periodicite', 'mois')).strip().lower()
                if periodicite not in ('mois', 'jour', 'ouvres'):
                    raise ValueError('Facturation invalide')
                nb_jours = _config_jours(b.get('nb_jours', 0), periodicite)
                c.execute(
                    "INSERT INTO parametres_scolaires(type,nom,cle,actif,tarif,periodicite,nb_jours) VALUES(?,?,?,1,?,?,?)",
                    (typ, nom, cle, tarif, periodicite, nb_jours)
                )
            else:
                c.execute(
                    "INSERT INTO parametres_scolaires(type,nom,cle,actif) VALUES(?,?,?,1)",
                    (typ, nom, cle)
                )
            return s.out(200, {'ok': 1})

        if len(p) == 2 and p[0] == 'configuration' and m == 'PUT':
            try:
                config_id = int(p[1])
            except ValueError:
                raise ValueError('Identifiant de configuration invalide')
            row = c.execute("SELECT id,type FROM parametres_scolaires WHERE id=? AND actif=1", (config_id,)).fetchone()
            if not row or row['type'] != 'option':
                raise ValueError('Option introuvable')
            nom = str(b.get('nom', '')).strip()
            if not nom or len(nom) > 60:
                raise ValueError('Le nom est obligatoire (60 caracteres maximum)')
            tarif = _config_tarif(b.get('tarif', 0))
            periodicite = str(b.get('periodicite', 'mois')).strip().lower()
            if periodicite not in ('mois', 'jour', 'ouvres'):
                raise ValueError('Facturation invalide')
            nb_jours = _config_jours(b.get('nb_jours', 0), periodicite)
            c.execute("UPDATE parametres_scolaires SET nom=?,tarif=?,periodicite=?,nb_jours=? WHERE id=?",
                      (nom, tarif, periodicite, nb_jours, config_id))
            return s.out(200, {'ok': 1})

        if len(p) == 2 and p[0] == 'configuration' and m == 'DELETE':
            try:
                config_id = int(p[1])
            except ValueError:
                raise ValueError('Identifiant de configuration invalide')
            c.execute("UPDATE parametres_scolaires SET actif=0 WHERE id=?", (config_id,))
            return s.out(200, {'ok': 1})

        # Montants attendus de cantine : independants des jours et des paiements encaisses.
        if p and p[0] == 'cantine-montants':
            autorises = {'Janvier','Février','Mars','Avril','Mai','Juin','Juillet','Août','Septembre','Octobre','Novembre','Décembre'}
            if len(p) == 1 and m == 'GET':
                return s.out(200, [dict(x) for x in c.execute('SELECT code,mois,annee,montant,commentaire FROM cantine_montants ORDER BY annee,mois,code').fetchall()])
            if len(p) == 2 and p[1] in ('commentaire','commentaires-import') and m == 'POST':
                lignes = b.get('lignes') if p[1] == 'commentaires-import' else [b]
                if not isinstance(lignes,list) or not lignes or len(lignes)>5000: raise ValueError('Liste invalide')
                for item in lignes:
                    code=str(item.get('code') or '').strip(); mois=str(item.get('mois') or '').strip()
                    annee=int(item.get('annee')); commentaire=str(item.get('commentaire') or '')[:1000]
                    if not 2000<=annee<=2100 or mois not in {'Commentaire annuel','Septembre','Octobre','Novembre','Décembre','Janvier','Février','Mars','Avril','Mai','Juin','Juillet'}: raise ValueError('Mois ou année invalide')
                    if not c.execute('SELECT 1 FROM familles WHERE code=?',(code,)).fetchone(): raise ValueError('Famille inconnue')
                    montant=item.get('montant')
                    if montant not in (None,''):
                        montant=float(montant)
                        if not __import__('math').isfinite(montant) or not 0<=montant<=10000000: raise ValueError('Montant invalide')
                    else: montant=None
                    c.execute("INSERT INTO cantine_montants(code,mois,annee,montant,commentaire) VALUES(?,?,?,?,?) ON CONFLICT(code,annee,mois) DO UPDATE SET montant=EXCLUDED.montant,commentaire=EXCLUDED.commentaire",(code,mois,annee,montant,commentaire))
                return s.out(200,{'ok':1})
            if len(p) == 2 and p[1] == 'import' and m == 'POST':
                lignes = b.get('lignes') if isinstance(b, dict) else None
                if not isinstance(lignes, list) or not lignes or len(lignes) > 5000:
                    raise ValueError('Fichier vide ou supérieur à 5000 montants')
                from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
                prepares=[]; vus=set()
                for n, ligne in enumerate(lignes,1):
                    try:
                        code=str(ligne['code']).strip(); mois=str(ligne['mois']).strip(); annee=int(ligne['annee'])
                        raw_montant=ligne.get('montant')
                        montant=None if raw_montant in (None,'') else Decimal(str(raw_montant).replace(',','.'))
                        if not code or mois not in autorises or not 2000<=annee<=2100 or (montant is not None and (not montant.is_finite() or montant<0 or montant>10000000)): raise ValueError()
                        if montant is not None: montant=float(montant.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP))
                    except (KeyError,ValueError,TypeError,InvalidOperation):
                        raise ValueError(f'Ligne {n} invalide')
                    key=(code,annee,mois)
                    if key in vus: raise ValueError(f'Doublon dans le fichier : {code} {mois} {annee}')
                    vus.add(key); prepares.append((code,mois,annee,montant))
                codes={x['code'] for x in c.execute('SELECT code FROM familles').fetchall()}
                for code,mois,annee,montant in prepares:
                    if code not in codes: raise ValueError('Famille inconnue : '+code)
                for code,mois,annee,montant in prepares:
                    if montant is None:
                        c.execute('DELETE FROM cantine_montants WHERE code=? AND annee=? AND mois=?',(code,annee,mois))
                    else:
                        c.execute("INSERT INTO cantine_montants(code,mois,annee,montant) VALUES(?,?,?,?) ON CONFLICT(code,annee,mois) DO UPDATE SET montant=EXCLUDED.montant",(code,mois,annee,montant))
                return s.out(200, {'ok':1,'importes':len(prepares)})
            return s.out(404, {'error':'introuvable'})

        # Paiements de cantine : stockage et historique totalement independants de la scolarite.
        if p and p[0] == 'cantine-paiements':
            autorises = {'Janvier','Février','Mars','Avril','Mai','Juin','Juillet','Août','Septembre','Octobre','Novembre','Décembre'}
            if len(p) == 1 and m == 'GET':
                return s.out(200, [dict(x) for x in c.execute(
                    'SELECT id,code,mois,annee,montant,TO_CHAR(date_paiement,$$YYYY-MM-DD$$) AS date_paiement,mode,commentaire,annule,TO_CHAR(annule_le,$$YYYY-MM-DD HH24:MI$$) AS annule_le,motif_annulation FROM cantine_paiements ORDER BY annee,mois,code,id'
                ).fetchall()])
            if len(p)==2 and p[1]=='remplacer' and m=='POST':
                lignes=b.get('lignes') if isinstance(b,dict) else None
                if not isinstance(lignes,list) or not lignes or len(lignes)>5000: raise ValueError('Liste invalide')
                vus=set(); prepared=[]
                for item in lignes:
                    code=str(item.get('code') or '').strip(); mois=str(item.get('mois') or '').strip(); annee=int(item.get('annee')); montant=float(item.get('montant'))
                    if (code,mois,annee) in vus: raise ValueError('Doublon CSV')
                    vus.add((code,mois,annee))
                    if mois not in autorises or not 2000<=annee<=2100 or not __import__('math').isfinite(montant) or not 0<=montant<=10000000: raise ValueError('Ligne invalide')
                    if not c.execute('SELECT 1 FROM familles WHERE code=?',(code,)).fetchone(): raise ValueError('Famille inconnue')
                    prepared.append((code,mois,annee,round(montant,2)))
                for code,mois,annee,montant in prepared:
                    c.execute("UPDATE cantine_paiements SET annule=TRUE,annule_le=NOW(),motif_annulation='Remplacé par import CSV' WHERE code=? AND mois=? AND annee=? AND commentaire='Import CSV cantine' AND annule=FALSE",(code,mois,annee))
                    if montant>0: c.execute("INSERT INTO cantine_paiements(code,mois,annee,montant,commentaire) VALUES(?,?,?,?,'Import CSV cantine')",(code,mois,annee,montant))
                return s.out(200,{'ok':1,'importes':len(prepared)})
            if len(p) == 2 and p[1] == 'import' and m == 'POST':
                lignes = b.get('lignes') if isinstance(b, dict) else None
                if not isinstance(lignes, list) or not lignes or len(lignes) > 5000:
                    raise ValueError('Fichier vide ou supérieur à 5000 lignes')
                from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
                prepares = []
                for n, ligne in enumerate(lignes, 1):
                    try:
                        code = str(ligne['code']).strip()
                        mois = str(ligne['mois']).strip()
                        annee = int(ligne['annee'])
                        montant = Decimal(str(ligne['montant']).replace(',', '.'))
                        if not code or mois not in autorises or not 2000 <= annee <= 2100 or not montant.is_finite() or montant <= 0 or montant > 10000000:
                            raise ValueError()
                        montant = float(montant.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                    except (KeyError, ValueError, TypeError, InvalidOperation):
                        raise ValueError(f'Ligne {n} invalide')
                    prepares.append((code, mois, annee, montant, str(ligne.get('commentaire') or '')[:500]))
                codes = {r['code'] for r in c.execute('SELECT code FROM familles').fetchall()}
                for code, mois, annee, montant, commentaire in prepares:
                    if code not in codes:
                        raise ValueError('Famille inconnue : ' + code)
                for code, mois, annee, montant, commentaire in prepares:
                    c.execute('INSERT INTO cantine_paiements(code,mois,annee,montant,commentaire) VALUES(?,?,?,?,?)',
                              (code,mois,annee,montant,commentaire))
                return s.out(200, {'ok':1,'importes':len(prepares)})
            if len(p) == 1 and m == 'POST':
                lignes = b if isinstance(b, list) else [b]
                if not lignes or len(lignes) > 5000:
                    raise ValueError('Paiement invalide')
                for ligne in lignes:
                    code = str(ligne.get('code') or '').strip()
                    mois = str(ligne.get('mois') or '').strip()
                    try:
                        annee = int(ligne.get('annee'))
                        montant = round(float(str(ligne.get('montant')).replace(',', '.')), 2)
                    except (TypeError, ValueError):
                        raise ValueError('Année ou montant invalide')
                    if not c.execute('SELECT 1 FROM familles WHERE code=?',(code,)).fetchone():
                        raise ValueError('Famille inconnue')
                    if mois not in autorises or not 2000 <= annee <= 2100:
                        raise ValueError('Mois ou année invalide')
                    if not __import__('math').isfinite(montant) or montant <= 0 or montant > 10000000:
                        raise ValueError('Le paiement doit être supérieur à 0')
                    date_paiement = ligne.get('date_paiement') or None
                    if date_paiement and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(date_paiement)):
                        raise ValueError('Date invalide')
                    c.execute('INSERT INTO cantine_paiements(code,mois,annee,montant,date_paiement,mode,commentaire) VALUES(?,?,?,?,?,?,?)',
                              (code,mois,annee,montant,date_paiement,str(ligne.get('mode') or '')[:80],str(ligne.get('commentaire') or '')[:500]))
                return s.out(200, {'ok':1,'crees':len(lignes)})

            if len(p) == 3 and p[2] == 'annuler' and m == 'POST':
                try:
                    pid = int(p[1])
                except ValueError:
                    raise ValueError('Identifiant invalide')
                motif = str(b.get('motif') or '').strip()[:500]
                paiement = c.execute(
                    'SELECT id,annule FROM cantine_paiements WHERE id=?',
                    (pid,)
                ).fetchone()
                if not paiement:
                    return s.out(404, {'error':'Paiement introuvable'})
                if paiement['annule']:
                    raise ValueError('Ce paiement est déjà annulé')
                c.execute(
                    "UPDATE cantine_paiements SET annule=TRUE,annule_le=NOW(),motif_annulation=? WHERE id=?",
                    (motif,pid)
                )
                return s.out(200, {'ok':1})

            if len(p) == 2:
                try:
                    pid = int(p[1])
                except ValueError:
                    raise ValueError('Identifiant invalide')
                if m == 'PUT':
                    old = c.execute('SELECT id,annule FROM cantine_paiements WHERE id=?',(pid,)).fetchone()
                    if not old:
                        return s.out(404, {'error':'Paiement introuvable'})
                    if old['annule']:
                        raise ValueError('Impossible de modifier un paiement annulé')
                    code = str(b.get('code') or '').strip()
                    mois = str(b.get('mois') or '').strip()
                    try:
                        annee = int(b.get('annee'))
                        montant = round(float(str(b.get('montant')).replace(',', '.')),2)
                    except (TypeError,ValueError):
                        raise ValueError('Année ou montant invalide')
                    if not c.execute('SELECT 1 FROM familles WHERE code=?',(code,)).fetchone():
                        raise ValueError('Famille inconnue')
                    if mois not in autorises or not 2000 <= annee <= 2100 or not __import__('math').isfinite(montant) or montant <= 0:
                        raise ValueError('Mois, année ou montant invalide')
                    date_paiement = b.get('date_paiement') or None
                    if date_paiement and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(date_paiement)):
                        raise ValueError('Date invalide')
                    c.execute('UPDATE cantine_paiements SET code=?,mois=?,annee=?,montant=?,date_paiement=?,mode=?,commentaire=? WHERE id=?',
                              (code,mois,annee,montant,date_paiement,str(b.get('mode') or '')[:80],str(b.get('commentaire') or '')[:500],pid))
                    return s.out(200, {'ok':1})
                if m == 'DELETE':
                    return s.out(400, {'error':'Suppression interdite. Utilisez la fonction Annuler.'})
            return s.out(404, {'error':'introuvable'})

        t = p[0]
        if t not in COLS:
            return s.out(404, {'error': 'introuvable'})
        if m == 'GET':
            cols = 'id,' + ','.join(COLS[t]) + (',classe_prec,redouble,annee' if t == 'eleves' else '')
            return s.out(200, [dict(r) for r in c.execute(f'SELECT {cols} FROM {t} ORDER BY id')])
        if m == 'POST' and len(p) == 3 and t == 'eleves' and p[2] == 'redouble':
            r = c.execute('SELECT classe_prec FROM eleves WHERE id=?', (p[1],)).fetchone()
            if not r or not r['classe_prec']:
                raise ValueError('Aucune classe precedente : modifiez la classe a la main')
            c.execute("UPDATE eleves SET classe=?,classe_prec='',redouble=redouble+1,annee=? WHERE id=?", (r['classe_prec'], sy(), p[1]))
            return s.out(200, {'ok': 1})
        if m == 'POST':
            L, ok, err = (b if isinstance(b, list) else [b]), [], []
            for i, d in enumerate(L, 1):
                c.execute('SAVEPOINT l')
                try:
                    pw = save(c, t, d)
                    ok.append({'code': pw})
                    c.execute('RELEASE SAVEPOINT l')
                except psycopg2.IntegrityError:
                    c.execute('ROLLBACK TO SAVEPOINT l')
                    err.append(f'Ligne {i} : deja existant')
                except (ValueError, KeyError) as e:
                    c.execute('ROLLBACK TO SAVEPOINT l')
                    err.append(f'Ligne {i} : {e}')
            if not ok and err and len(L) == 1:
                raise ValueError(err[0])
            return s.out(200, {'crees': ok, 'erreurs': err})
        i = int(p[1])
        if m == 'PUT':
            if t == 'acces' and i == u['id'] and str(b.get('actif', 1)) == '0':
                raise ValueError('Vous ne pouvez pas desactiver votre propre compte')
            save(c, t, b, i)
            return s.out(200, {'ok': 1})
        if m == 'DELETE':
            if t == 'payeurs':
                pr = c.execute('SELECT principal FROM payeurs WHERE id=?', (i,)).fetchone()
                if pr and pr['principal']:
                    raise ValueError('Le payeur principal se modifie depuis la fiche famille')
            if t == 'acces' and i == u['id']:
                raise ValueError('Vous ne pouvez pas supprimer votre propre compte')
            if t == 'eleves':
                c.execute('DELETE FROM cantine_jours WHERE eleve_id=?', (i,))
                old = c.execute('SELECT famille FROM eleves WHERE id=?', (i,)).fetchone()
                if old and old['famille']:
                    c.execute("UPDATE familles SET nb_enfants=(SELECT COUNT(*) FROM eleves WHERE famille=? AND actif=1 AND id<>?) WHERE code=?",
                              (old['famille'], i, old['famille']))
            if t == 'familles':
                c.execute('DELETE FROM cantine_jours WHERE famille=(SELECT code FROM familles WHERE id=?)', (i,))
                c.execute('DELETE FROM paiements WHERE code=(SELECT code FROM familles WHERE id=?)', (i,))
                c.execute('DELETE FROM ajustements_mois WHERE code=(SELECT code FROM familles WHERE id=?)', (i,))
                c.execute('DELETE FROM cantine_paiements WHERE code=(SELECT code FROM familles WHERE id=?)', (i,))
                c.execute('DELETE FROM cantine_montants WHERE code=(SELECT code FROM familles WHERE id=?)', (i,))
                c.execute('DELETE FROM payeurs WHERE code=(SELECT code FROM familles WHERE id=?)', (i,))
                c.execute("UPDATE eleves SET famille='' WHERE famille=(SELECT code FROM familles WHERE id=?)", (i,))
            c.execute(f'DELETE FROM {t} WHERE id=?', (i,))
            return s.out(200, {'ok': 1})
if __name__ == '__main__':
    if not URL: sys.exit("DATABASE_URL manquante : collez l'URL de connexion Neon (voir LISEZMOI.txt)")
    port = int(os.environ.get('PORT', sys.argv[1] if len(sys.argv) > 1 else 8000))
    init()
    print(f'Application sur le port {port}')
    ThreadingHTTPServer(('0.0.0.0', port), H).serve_forever()
