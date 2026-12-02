import struct
class D:
    def __init__(s,b,p=0): s.b=b; s.p=p
    def u(s,f): v=struct.unpack_from('>'+f,s.b,s.p); s.p+=struct.calcsize('>'+f); return v[0] if len(v)==1 else v
    def key(s):
        n=s.u('I'); 
        if n==0: n=4
        k=s.b[s.p:s.p+n].decode('latin1'); s.p+=n; return k
    def ustr(s):
        n=s.u('I'); t=s.b[s.p:s.p+2*n].decode('utf-16-be','ignore'); s.p+=2*n; return t.rstrip('\x00')
    def desc(s):
        s.ustr(); s.key(); n=s.u('I'); out={}
        for _ in range(n):
            k=s.key(); t=s.b[s.p:s.p+4].decode('latin1'); s.p+=4; out[k]=s.item(t)
        return out
    def item(s,t):
        if t in ('Objc','GlbO'): return s.desc()
        if t=='VlLs':
            n=s.u('I'); r=[]
            for _ in range(n): tt=s.b[s.p:s.p+4].decode('latin1'); s.p+=4; r.append(s.item(tt))
            return r
        if t=='doub': return s.u('d')
        if t=='UntF': s.p+=4; return s.u('d')
        if t=='UnFl':
            s.p+=4; n=s.u('I'); return list(struct.unpack_from('>%dd'%n,s.b,s.p)) if not setattr(s,'p',s.p+8*n) else None
        if t=='TEXT': return s.ustr()
        if t=='enum': return (s.key(),s.key())
        if t=='long': return s.u('i')
        if t=='comp': return s.u('q')
        if t=='bool': return bool(s.u('B'))
        if t=='type' or t=='GlbC': s.ustr(); return s.key()
        if t=='tdta': n=s.u('I'); v=s.b[s.p:s.p+n]; s.p+=n; return v
        if t=='obj ':
            n=s.u('I'); r=[]
            for _ in range(n):
                tt=s.b[s.p:s.p+4].decode('latin1'); s.p+=4
                if tt=='prop': s.ustr(); r.append((s.key(),s.key()))
                elif tt=='Clss': s.ustr(); r.append(s.key())
                elif tt=='Enmr': s.ustr(); r.append((s.key(),s.key(),s.key()))
                elif tt=='rele': s.ustr(); s.key(); r.append(s.u('I'))
                elif tt=='Idnt' or tt=='indx': r.append(s.u('I'))
                elif tt=='name': s.ustr(); s.key(); r.append(s.ustr())
            return r
        if t=='ObAr':
            cnt=s.u('I'); s.ustr(); s.key(); n=s.u('I'); out={}
            for _ in range(n):
                k=s.key(); tt=s.b[s.p:s.p+4].decode('latin1'); s.p+=4
                if tt=='UnFl':
                    s.p+=4; m=s.u('I'); out[k]=list(struct.unpack_from('>%dd'%m,s.b,s.p)); s.p+=8*m
                else: out[k]=s.item(tt)
            return out
        if t=='alis': n=s.u('I'); s.p+=n; return None
        raise ValueError('type '+t+' at %d'%s.p)
def sole(b):
    d=D(b); key=d.b[0:4]; d.p=8  # 'soLD' + version
    d.p+=4  # descriptor version
    return d.desc()
