import sys,re,collections
agg=collections.Counter(); cnt=collections.Counter()
for path in sys.argv[1:]:
    lines=open(path,errors='ignore').read().split('\n')
    i=0
    while i<len(lines):
        if lines[i]=='exec' and i+1<len(lines):
            cmd=lines[i+1]; j=i+2
            if j<len(lines) and re.search(r'(succeeded|exited|failed) in',lines[j]): j+=1
            k=j
            while k<len(lines) and lines[k] not in ('exec','codex','thinking','tokens used'): k+=1
            size=sum(len(x)+1 for x in lines[j:k])
            m=re.search(r"-lc '?\"?([^ ]+(?: [^ ]+)?)",cmd); key=(m.group(1) if m else cmd[:40])[:40]
            for pat,name in [('cat ','cat'),('sed -n','sed -n'),('rg ','rg'),('grep','grep'),('git diff','git diff'),('git show','git show'),('gh ','gh'),('pnpm','pnpm'),('vitest','vitest'),('aws ','aws'),('psql','psql'),('nl -ba','nl -ba'),('python','python'),('node ','node')]:
                if pat in cmd: key=name; break
            agg[key]+=size; cnt[key]+=1; i=k
        else: i+=1
tot=sum(agg.values())
for k,v in agg.most_common(12): print(f"{v/tot*100:5.1f}%\t{v:>10}\t{cnt[k]:>5}回\t{k}")
print('total_bytes',tot)
