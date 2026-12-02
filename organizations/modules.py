MODULES = {
    'kafic': [
        ('Prijem namirnica', 'Šta je ušlo u objekat i od koga.'),
        ('Temperature frižidera', 'Dnevno praćenje rashladnih uređaja.'),
        ('Higijena prostora', 'Čišćenje šanka, kuhinje i toaleta.'),
        ('Kontrola štetočina', 'Plan i evidencija DDD mera.'),
    ],
    'poslasticarnica': [
        ('Prijem sirovina', 'Brašno, kremovi, jaja i mlečni proizvodi.'),
        ('Hlađenje vitrina', 'Temperature izložbenih vitrina.'),
        ('Alergeni', 'Označavanje alergena na deklaracijama.'),
        ('Pečenje', 'Režim pečenja kolača i peciva.'),
    ],
    'proizvodnja': [
        ('Radni nalog', 'Serije sirovina ugrađene u gotov proizvod.'),
        ('CCP temperature', 'Hlađenje i pečenje kao kritične tačke.'),
        ('Sledljivost', 'Put proizvoda od prijema do kupca.'),
        ('Kontrola sita', 'Ispravnost sita pri prosejavanju brašna.'),
    ],
    'pekara': [
        ('Prijem brašna', 'Ulaz brašna, kvasca i ostalih sirovina.'),
        ('Pečenje', 'Režim peći i serije gotovog pečiva.'),
        ('Hlađenje', 'Temperature magacina i rashladnih komora.'),
        ('Higijena', 'Čišćenje mezara, peći i radnih površina.'),
    ],
    'restoran': [
        ('Prijem namirnica', 'Ulaz robe i kontrola isporučioca.'),
        ('Temperature frižidera', 'Dnevno praćenje rashladnih uređaja.'),
        ('Higijena kuhinje', 'Čišćenje kuhinje, posuđa i toaleta.'),
        ('Alergeni', 'Označavanje alergena u jelovniku.'),
    ],
    'mesara': [
        ('Prijem mesa', 'Ulaz mesa i praćenje hladnog lanca.'),
        ('Temperature komora', 'Hlađenje i zamrzavanje.'),
        ('Higijena rada', 'Čišćenje stolova, noževa i mašina.'),
        ('Sledljivost', 'Poreklo i serije mesa.'),
    ],
    'market': [
        ('Prijem robe', 'Ulaz robe i kontrola isporuke.'),
        ('Hladni lanac', 'Frižideri, zamrzivači i vitrine.'),
        ('Rok trajanja', 'Praćenje datuma i izdvajanje robe.'),
        ('Higijena objekta', 'Čistoća magacina i prodajnog prostora.'),
    ],
    'hotel': [
        ('Prijem namirnica', 'Ulaz robe za hotelijersku kuhinju.'),
        ('Buffet i služenje', 'Kontrola temperature pri služenju.'),
        ('Higijena', 'Čišćenje kuhinje, buffet linije i magacina.'),
        ('Rashladni uređaji', 'Dnevne temperature frižidera.'),
    ],
    'kolektivna-ishrana': [
        ('Plan ishrane', 'Jelovnik i dnevna priprema obroka.'),
        ('Prijem namirnica', 'Ulaz robe i kontrola isporučioca.'),
        ('Temperature', 'Hlađenje i držanje gotove hrane.'),
        ('Higijena', 'Čišćenje kuhinje, trpezarije i opreme.'),
    ],
    'catering': [
        ('Prijem sirovina', 'Ulaz namirnica za pripremu.'),
        ('Transport', 'Temperature tokom dostave.'),
        ('Priprema i pakovanje', 'Kontrola gotovih porcija.'),
        ('Higijena vozila', 'Čistoća opreme i vozila.'),
    ],
    'brza-hrana': [
        ('Prijem namirnica', 'Ulaz poluproizvoda i sirovina.'),
        ('Frižideri', 'Temperature rashladnih uređaja.'),
        ('Priprema', 'Prženje, grill i držanje gotovih jela.'),
        ('Higijena šanka', 'Čišćenje radnog prostora i opreme.'),
    ],
}

DEFAULT_MODULES = [
    ('Prijem', 'Ulaz sirovina i ambalaže.'),
    ('Higijena', 'Čišćenje prostora i opreme.'),
    ('Zapisi', 'Dnevne evidencije za ovu delatnost.'),
]
