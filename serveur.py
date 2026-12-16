#!/usr/bin/env python3
"""Scolarité - serveur HTTP. Python 3 seul, aucune installation.
Lancer :  python3 serveur.py [port] [hote]   (defaut 8000, 127.0.0.1 ; hote 0.0.0.0 = tout le reseau)"""
import json, os, re, sqlite3, hashlib, secrets, hmac, sys, time, unicodedata, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

D = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(D, 'scolarite.db')
CL = ["CP", "CE1", "CE2", "CM1", "CM2", "6e", "5e", "4e", "3e", "2nde", "1ère", "Terminale"]  # ordre des classes
COLS = {'familles': ['code', 'nom', 'prenom', 'nb_enfants', 'mensualite', 'jour', 'mode'],
        'paiements': ['code', 'mois', 'montant', 'commentaire'],
        'acces': ['login', 'role', 'nom', 'prenom', 'classe', 'famille', 'actif']}
NUM = {'nb_enfants', 'mensualite', 'jour', 'montant', 'actif'}
NEED = {'familles': 'code', 'paiements': 'code', 'acces': 'login'}
SCH = """CREATE TABLE IF NOT EXISTS familles(id INTEGER PRIMARY KEY,code TEXT UNIQUE NOT NULL,nom,prenom,nb_enfants INT DEFAULT 1,mensualite REAL DEFAULT 0,jour INT,mode);
CREATE TABLE IF NOT EXISTS paiements(id INTEGER PRIMARY KEY,code TEXT NOT NULL,mois,montant REAL,commentaire);
CREATE TABLE IF NOT EXISTS acces(id INTEGER PRIMARY KEY,login TEXT UNIQUE NOT NULL,pw TEXT NOT NULL,role TEXT DEFAULT 'eleve',nom,prenom,classe,classe_prec,annee INT,redouble INT DEFAULT 0,famille,actif INT DEFAULT 1,defaut INT DEFAULT 0);"""
SES = {}


def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c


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
            try: r[k] = float(str(r[k]).replace(',', '.'))
            except ValueError: raise ValueError(k + ' invalide')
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
    if not r.get(NEED[t]): raise ValueError(NEED[t] + ' requis')
    if id is None: c.execute(f"INSERT INTO {t}({','.join(r)}) VALUES({','.join('?' * len(r))})", list(r.values()))
    else: c.execute(f"UPDATE {t} SET {','.join(k + '=?' for k in r)} WHERE id=?", [*r.values(), id])
    return pw


def init():
    c = db(); c.executescript(SCH)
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
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e: s.out(400, {'error': str(e)})
        except sqlite3.IntegrityError: s.out(409, {'error': 'Deja utilise (identifiant ou code en double)'})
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
            return s.out(200, {'ok': 1}, hdr=[('Set-Cookie', f'sid={t}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800')])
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
                    pay = c.execute('SELECT COALESCE(SUM(montant),0) FROM paiements WHERE code=?', (f['code'],)).fetchone()[0]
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
                try:
                    pw = save(c, t, d)
                    if t == 'acces': ok.append({'login': d.get('login') or c.execute('SELECT login FROM acces ORDER BY id DESC LIMIT 1').fetchone()[0], 'password': pw, 'nom': d.get('nom', ''), 'prenom': d.get('prenom', '')})
                    else: ok.append({})
                except sqlite3.IntegrityError: err.append(f'Ligne {i} : deja existant')
                except (ValueError, KeyError) as e: err.append(f'Ligne {i} : {e}')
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
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    host = sys.argv[2] if len(sys.argv) > 2 else '127.0.0.1'
    init()
    print(f'Application sur http://{host if host != "0.0.0.0" else "localhost"}:{port}  (Ctrl+C pour arreter)')
    ThreadingHTTPServer((host, port), H).serve_forever()
