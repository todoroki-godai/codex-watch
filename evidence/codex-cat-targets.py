import sys,re,collections
agg=collections.Counter(); cnt=collections.Counter()
for path in sys.argv[1:]:
    L=open(path,errors='ignore').read().split('\n'); i=0
    while i<len(L):
        if L[i]=='exec' and i+1<len(L):
            cmd=L[i+1]; j=i+2
            if j<len(L) and re.search(r'(succeeded|exited|failed) in',L[j]): j+=1
            k=j
            while k<len(L) and L[k] not in ('exec','codex','thinking','tokens used'): k+=1
            if re.search(r"\b(cat|rg|sed -n)\b",cmd):
                size=sum(len(x)+1 for x in L[j:k])
                t=re.findall(r'([\w./~-]+\.(?:md|ts|tsx|log|csv|json|txt|report|sql|mjs|py))',cmd)
                key=re.sub(r'.*/','',t[-1]) if t else 'その他'
                key=re.sub(r'\d{8}-\d{6}-\d+','<run>',key)
                agg[key]+=size; cnt[key]+=1
            i=k
        else: i+=1
tot=sum(agg.values())
for k,v in agg.most_common(15): print(f"{v/tot*100:5.1f}%\t{v:>9}\t{cnt[k]:>4}回\t{k}")
