from PIL import Image, ImageDraw, ImageFont, ImageFilter
import random, os
FB='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
FR='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
W,H=2500,1500
def make(fname, rows, seed):
    random.seed(seed)
    img=Image.new('RGB',(W,H),(214,216,212)); d=ImageDraw.Draw(img)
    for y in (60,740,1440):
        d.rectangle([0,y,W,y+22],fill=(150,152,150))
    def produce(x0,y0,x1,y1,col,kind):
        for i in range(55):
            cx=random.randint(x0,x1); cy=random.randint(y0,y1)
            r=random.randint(40,60)
            if False:
                d.arc([cx-r,cy-r//2,cx+r,cy+r],200,340,fill=(232,202,52),width=24)
            else:
                c=tuple(max(0,min(255,v+random.randint(-18,18))) for v in col)
                d.ellipse([cx-r,cy-int(r*.85),cx+r,cy+int(r*.85)],fill=c,outline=tuple(max(0,v-30) for v in c))
    def tag(x,y,name,rub,kop,old):
        tw,th=400,250
        bg=(250,250,248)
        d.rectangle([x,y,x+tw,y+th],fill=bg,outline=(120,120,120),width=3)
        f=ImageFont.truetype(FR,30)
        words=name.split(' '); lines=[]; cur=''
        for w in words:
            if len(cur+' '+w)>24: lines.append(cur); cur=w
            else: cur=(cur+' '+w).strip()
        lines.append(cur)
        yy=y+12
        for ln in lines:
            d.text((x+16,yy),ln,font=f,fill=(20,20,20)); yy+=36
        big=ImageFont.truetype(FB,124); small=ImageFont.truetype(FB,58)
        py=y+th-150
        d.text((x+22,py),rub,font=big,fill=(10,10,10))
        bw=d.textlength(rub,font=big)
        d.text((x+26+bw,py+8),kop,font=small,fill=(10,10,10))
        kw=d.textlength(kop,font=small)
        if old:
            of=ImageFont.truetype(FR,40)
            ow=d.textlength(old,font=of)
            ox=x+tw-ow-22; oy=y+70
            d.text((ox,oy),old,font=of,fill=(50,50,50))
            d.line([ox-4,oy+28,ox+ow+4,oy+24],fill=(200,30,30),width=4)
            d.text((ox,oy-30),'без карты',font=ImageFont.truetype(FR,24),fill=(50,50,50))
        d.text((x+tw-105,y+th-34),'за 1 кг',font=ImageFont.truetype(FR,24),fill=(60,60,60))
    for ri,row in enumerate(rows):
        top=90+ri*680
        for ci,(name,col,kind,t) in enumerate(row):
            x0=190+ci*560
            produce(x0+10,top+10,x0+390,top+330,col,kind)
            tag(x0+15,top+350,t[0],t[1],t[2],t[3])
    img=img.filter(ImageFilter.GaussianBlur(0.6))
    os.makedirs('demo/photos',exist_ok=True)
    img.save('demo/photos/'+fname,quality=92)
G=(90,160,60); YG=(170,190,70); B=(240,210,60); O=(240,130,30); BR=(170,130,80); R=(210,50,40)
make('DEMO_0001.jpg',[
 [('Яблоки',G,'',('Яблоки Гренни Смут, 1 кг','149','99',None)),('Груши',YG,'',('Груши Конференция, 1 кг','199','99',None)),('Бананы',B,'',('Бананы, 1 кг','89','99',None)),],
 [('Апельсины',O,'',('Апельсины, 1 кг','139','99',None)),('Мандарины',O,'',('Мандарины, 1 кг','179','99','229,99')),('Киви',BR,'',('Киви, 1 кг','249','99',None))]],1)
make('DEMO_0002.jpg',[
 [('Картофель',BR,'',('Картофель молодой, 1 кг','49','99',None)),('Морковь',O,'',('Морковь мытая, 1 кг','59','90',None)),('Лук',(215,180,90),'',('Лук репчатый, 1 кг','39','99',None))],
 [('Свёкла',(140,30,60),'',('Свёкла столовая, 1 кг','44','99',None)),('Помидоры Сливка',R,'',('Помидоры Сливка, 1 кг','259','99','319,99')),('Капуста',(150,200,110),'',('Капуста белокочанная, кг','34','99',None))]],2)
