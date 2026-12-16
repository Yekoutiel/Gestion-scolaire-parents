#!/usr/bin/env python3
"""Scolarite - serveur HTTP + base PostgreSQL (Neon).
Variable obligatoire : DATABASE_URL (URL de connexion Neon). Optionnel : PORT (defaut 8000).
Lancer :  python3 serveur.py"""
import json, os, re, hashlib, secrets, hmac, sys, time, unicodedata, datetime as dt
import psycopg2
from psycopg2.extras import RealDictCursor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

D = os.path.dirname(os.path.abspath(__file__))
URL = os.environ.get('DATABASE_URL', '')
CL = ["CP", "CE1", "CE2", "CM1", "CM2", "6e", "5e", "4e", "3e", "2nde", "1ère", "Terminale"]  # ordre des classes
COLS = {'familles': ['code', 'nom', 'prenom', 'nb_enfants', 'mensualite', 'jour', 'mode'],
        'paiements': ['code', 'mois', 'montant', 'commentaire'],
        'acces': ['login', 'role', 'nom', 'prenom', 'classe', 'famille', 'actif']}
NUM = {'nb_enfants', 'mensualite', 'jour', 'montant', 'actif'}
INTS = {'nb_enfants', 'jour', 'actif'}
NEED = {'familles': 'code', 'paiements': 'code', 'acces': 'login'}
SCH = """CREATE TABLE IF NOT EXISTS familles(id SERIAL PRIMARY KEY,code TEXT UNIQUE NOT NULL,nom TEXT,prenom TEXT,nb_enfants INT DEFAULT 1,mensualite DOUBLE PRECISION DEFAULT 0,jour INT,mode TEXT);
CREATE TABLE IF NOT EXISTS paiements(id SERIAL PRIMARY KEY,code TEXT NOT NULL,mois TEXT,montant DOUBLE PRECISION,commentaire TEXT);
CREATE TABLE IF NOT EXISTS acces(id SERIAL PRIMARY KEY,login TEXT UNIQUE NOT NULL,pw TEXT NOT NULL,role TEXT DEFAULT 'eleve',nom TEXT,prenom TEXT,classe TEXT,classe_prec TEXT,annee INT,redouble INT DEFAULT 0,famille TEXT,actif INT DEFAULT 1,defaut INT DEFAULT 0);"""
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
    for r in c.execute("SELECT id,classe,annee FROM acces WHERE role='eleve' AND annee<?", (y,)).fetchall():
        if r['classe'] in CL:
            i, k = CL.index(r['classe']), y - r['annee']; n = i + k
            c.execute("UPDATE acces SET classe=?,classe_prec=?,annee=? WHERE id=?",
                      (CL[n] if n < len(CL) else 'Sorti', CL[min(n - 1, len(CL) - 1)], y, r['id']))
        else:
            c.execute("UPDATE acces SET annee=? WHERE id=?", (y, r['id']))
    c.commit()


def mklogin(c, r):
    b = (slug(r.get('prenom')) + '.' + slug(r.get('nom'))).strip('.') or 'eleve'
    l, i = b, 1
    while c.execute('SELECT 1 FROM acces WHERE login=?', (l,)).fetchone():
        i += 1; l = b + str(i)
    return l


def save(c, t, d, id=None):
    r = {k: (d[k].strip() if isinstance(d[k], str) else d[k]) for k in COLS[t] if k in d}
    for k in NUM & r.keys():
        if r[k] in ('', None): r[k] = None
        else:
            try: r[k] = float(str(r[k]).replace(',', '.')); r[k] = int(r[k]) if k in INTS else r[k]
            except ValueError: raise ValueError(k + ' invalide')
    if t == 'familles' and id is None and not r.get('code'):  # code famille automatique : F001, F002...
        n = c.execute("SELECT COALESCE(MAX(CAST(SUBSTRING(code FROM '[0-9]+') AS INT)),0)+1 AS n FROM familles WHERE code ~ '^F[0-9]+$'").fetchone()['n']
        r['code'] = 'F%03d' % n
    pw = None
    if t == 'acces':
        if r.get('role', 'eleve') not in ('admin', 'eleve'): raise ValueError('role invalide')
        if id is None:
            r.setdefault('role', 'eleve')
            if not r.get('login'):
                if not (r.get('nom') or r.get('prenom')): raise ValueError('nom ou identifiant requis')
                r['login'] = mklogin(c, r)
            pw = d.get('password') or secrets.token_urlsafe(6)
            r.update(pw=hp(pw), annee=sy())
        else:
            if d.get('password'): r['pw'] = hp(d['password']); r['defaut'] = 0
            o = c.execute('SELECT classe FROM acces WHERE id=?', (id,)).fetchone()
            if o and 'classe' in r and r['classe'] != o['classe']: r['annee'] = sy()  # correction manuelle (ex. redoublant)
    if (id is None or NEED[t] in r) and not r.get(NEED[t]): raise ValueError(NEED[t] + ' requis')
    if id is None: c.execute(f"INSERT INTO {t}({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))
    else: c.execute(f"UPDATE {t} SET {','.join(k + '=?' for k in r)} WHERE id=?", [*r.values(), id])
    return pw


def init():
    c = db(); c.execute(SCH)
    if not c.execute("SELECT 1 FROM acces WHERE role='admin'").fetchone():
        c.execute("INSERT INTO acces(login,pw,role,nom,annee,defaut) VALUES('admin',?,'admin','Administrateur',?,1)", (hp('admin1234'), sy()))
        print("Compte administrateur cree : admin / admin1234  (a changer des la 1ere connexion)")
    sd = os.path.join(D, 'seed.json')
    if os.path.exists(sd) and not c.execute('SELECT 1 FROM familles').fetchone():
        s = json.load(open(sd, encoding='utf-8'))
        for t in ('familles', 'paiements'):
            for r in s[t]: save(c, t, r)
    promote(c); c.commit(); c.close()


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
        except psycopg2.IntegrityError: c.rollback(); s.out(409, {'error': 'Deja utilise (identifiant ou code en double)'})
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
        u = s.user(c)
        if not u: return s.out(401, {'error': 'Connexion requise'})
        if p == ['logout']:
            SES.pop(s.sid(), None); return s.out(200, {'ok': 1}, hdr=[('Set-Cookie', 'sid=; Max-Age=0; Path=/')])
        promote(c)
        u = s.user(c)
        if p == ['me']:
            r = {k: u[k] for k in ('id', 'login', 'role', 'nom', 'prenom', 'classe', 'famille', 'defaut', 'redouble')}
            r.update(annee=sy(), classes=CL)
            if u['role'] == 'eleve' and u['famille']:
                f = c.execute('SELECT * FROM familles WHERE code=?', (u['famille'],)).fetchone()
                if f:
                    pay = c.execute('SELECT COALESCE(SUM(montant),0) AS s FROM paiements WHERE code=?', (f['code'],)).fetchone()['s']
                    tot = (f['mensualite'] or 0) * 12 * (f['nb_enfants'] or 0)
                    r['fam'] = dict(code=f['code'], total=tot, paye=pay, reste=tot - pay)
            return s.out(200, r)
        if p == ['password'] and m == 'PUT':
            if not ck(str(b.get('ancien', '')), u['pw']): raise ValueError('Ancien mot de passe incorrect')
            if len(str(b.get('nouveau', ''))) < 6: raise ValueError('6 caracteres minimum')
            c.execute('UPDATE acces SET pw=?,defaut=0 WHERE id=?', (hp(b['nouveau']), u['id'])); return s.out(200, {'ok': 1})
        if u['role'] != 'admin': return s.out(403, {'error': 'Reserve a l\'administrateur'})
        t = p[0]
        if t not in COLS: return s.out(404, {'error': 'introuvable'})
        if m == 'GET':
            cols = 'id,' + ','.join(COLS[t]) + (',classe_prec,redouble,annee' if t == 'acces' else '')
            return s.out(200, [dict(r) for r in c.execute(f'SELECT {cols} FROM {t} ORDER BY id')])
        if m == 'POST' and len(p) == 3 and t == 'acces' and p[2] == 'redouble':  # redoublement : retour a la classe precedente
            r = c.execute('SELECT classe_prec FROM acces WHERE id=?', (p[1],)).fetchone()
            if not r or not r['classe_prec']: raise ValueError('Aucune classe precedente : modifiez la classe a la main')
            c.execute("UPDATE acces SET classe=?,classe_prec='',redouble=redouble+1,annee=? WHERE id=?", (r['classe_prec'], sy(), p[1]))
            return s.out(200, {'ok': 1})
        if m == 'POST':  # un ou plusieurs (import en masse)
            L, ok, err = (b if isinstance(b, list) else [b]), [], []
            for i, d in enumerate(L, 1):
                c.execute('SAVEPOINT l')
                try:
                    pw = save(c, t, d)
                    if t == 'acces': ok.append({'login': c.execute('SELECT login FROM acces ORDER BY id DESC LIMIT 1').fetchone()['login'], 'password': pw, 'nom': d.get('nom', ''), 'prenom': d.get('prenom', '')})
                    else: ok.append({})
                    c.execute('RELEASE SAVEPOINT l')
                except psycopg2.IntegrityError: c.execute('ROLLBACK TO SAVEPOINT l'); err.append(f'Ligne {i} : deja existant')
                except (ValueError, KeyError) as e: c.execute('ROLLBACK TO SAVEPOINT l'); err.append(f'Ligne {i} : {e}')
            if not ok and err and len(L) == 1: raise ValueError(err[0])
            return s.out(200, {'crees': ok, 'erreurs': err})
        i = int(p[1])
        if m == 'PUT':
            if t == 'acces' and i == u['id'] and (b.get('role', 'admin') != 'admin' or str(b.get('actif', 1)) == '0'):
                raise ValueError('Vous ne pouvez pas retirer vos propres droits')
            save(c, t, b, i); return s.out(200, {'ok': 1})
        if m == 'DELETE':
            if t == 'acces' and i == u['id']: raise ValueError('Vous ne pouvez pas supprimer votre propre compte')
            if t == 'familles':
                c.execute('DELETE FROM paiements WHERE code=(SELECT code FROM familles WHERE id=?)', (i,))
            c.execute(f'DELETE FROM {t} WHERE id=?', (i,)); return s.out(200, {'ok': 1})


if __name__ == '__main__':
    if not URL: sys.exit("DATABASE_URL manquante : collez l'URL de connexion Neon (voir LISEZMOI.txt)")
    port = int(os.environ.get('PORT', sys.argv[1] if len(sys.argv) > 1 else 8000))
    init()
    print(f'Application sur le port {port}')
    ThreadingHTTPServer(('0.0.0.0', port), H).serve_forever()
