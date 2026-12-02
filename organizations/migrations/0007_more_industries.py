from django.db import migrations


INDUSTRIES = [
    (
        'pekara',
        'Pekara',
        'Hleb i peciva: pečenje, hlađenje i sledljivost sirovina.',
        4,
    ),
    (
        'restoran',
        'Restoran',
        'Kuhinja i sala: prijem, temperature, higijena i alergeni.',
        5,
    ),
    (
        'mesara',
        'Mesara',
        'Meso i mesne prerađevine: hladni lanac i čistoća radnog prostora.',
        6,
    ),
    (
        'market',
        'Market',
        'Maloprodaja hrane: frižideri, rok trajanja i prijem robe.',
        7,
    ),
    (
        'hotel',
        'Hotel',
        'Kuhinja i buffet: priprema, služenje i kontrola rashladnih uređaja.',
        8,
    ),
    (
        'kolektivna-ishrana',
        'Kolektivna ishrana',
        'Škole, bolnice i menze: plan ishrane, higijena i dnevni zapisi.',
        9,
    ),
    (
        'catering',
        'Catering',
        'Priprema i dostava hrane: transport, temperature i sledljivost.',
        10,
    ),
    (
        'brza-hrana',
        'Brza hrana',
        'Brza priprema: frižideri, prženje, higijena šanka i opreme.',
        11,
    ),
]


def seed_industries(apps, schema_editor):
    Industry = apps.get_model('organizations', 'Industry')
    for code, name, description, sort_order in INDUSTRIES:
        Industry.objects.update_or_create(
            code=code,
            defaults={
                'name': name,
                'description': description,
                'sort_order': sort_order,
            },
        )


def remove_industries(apps, schema_editor):
    Industry = apps.get_model('organizations', 'Industry')
    Industry.objects.filter(code__in=[row[0] for row in INDUSTRIES]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('organizations', '0006_location_address'),
    ]

    operations = [
        migrations.RunPython(seed_industries, remove_industries),
    ]
