"""Static reference data for the international guest check-in wizard.

Kept as plain Python (not a package like django-countries) so
Guest.nationality stays a free CharField — no FK, no migration of existing
free-text guest records, no new dependency for a single dropdown.
"""

_OTHER_COUNTRIES = [
    'Afghanistan', 'Albania', 'Algeria', 'Andorra', 'Angola', 'Argentina', 'Armenia',
    'Australia', 'Austria', 'Azerbaijan', 'Bahamas', 'Bahrain', 'Bangladesh', 'Barbados',
    'Belarus', 'Belgium', 'Belize', 'Benin', 'Bhutan', 'Bolivia', 'Bosnia and Herzegovina',
    'Botswana', 'Brazil', 'Brunei', 'Bulgaria', 'Burkina Faso', 'Burundi', 'Cambodia',
    'Cameroon', 'Canada', 'Chad', 'Chile', 'China', 'Colombia', 'Costa Rica', 'Croatia',
    'Cuba', 'Cyprus', 'Czech Republic', 'Denmark', 'Djibouti', 'Dominican Republic',
    'Ecuador', 'Egypt', 'El Salvador', 'Estonia', 'Ethiopia', 'Fiji', 'Finland', 'France',
    'Gabon', 'Gambia', 'Georgia', 'Germany', 'Ghana', 'Greece', 'Guatemala', 'Guinea',
    'Guyana', 'Haiti', 'Honduras', 'Hong Kong', 'Hungary', 'Iceland', 'Indonesia', 'Iran',
    'Iraq', 'Ireland', 'Israel', 'Italy', 'Ivory Coast', 'Jamaica', 'Japan', 'Jordan',
    'Kazakhstan', 'Kenya', 'Kuwait', 'Kyrgyzstan', 'Laos', 'Latvia', 'Lebanon', 'Lesotho',
    'Liberia', 'Libya', 'Liechtenstein', 'Lithuania', 'Luxembourg', 'Madagascar', 'Malawi',
    'Malaysia', 'Maldives', 'Mali', 'Malta', 'Mauritania', 'Mauritius', 'Mexico', 'Moldova',
    'Monaco', 'Mongolia', 'Montenegro', 'Morocco', 'Mozambique', 'Myanmar', 'Namibia',
    'Nepal', 'Netherlands', 'New Zealand', 'Nicaragua', 'Niger', 'Nigeria', 'North Korea',
    'North Macedonia', 'Norway', 'Oman', 'Pakistan', 'Palestine', 'Panama',
    'Papua New Guinea', 'Paraguay', 'Peru', 'Philippines', 'Poland', 'Portugal', 'Qatar',
    'Romania', 'Russia', 'Rwanda', 'Saudi Arabia', 'Senegal', 'Serbia', 'Seychelles',
    'Sierra Leone', 'Singapore', 'Slovakia', 'Slovenia', 'Somalia', 'South Africa',
    'South Korea', 'South Sudan', 'Spain', 'Sri Lanka', 'Sudan', 'Suriname', 'Sweden',
    'Switzerland', 'Syria', 'Taiwan', 'Tajikistan', 'Tanzania', 'Thailand', 'Togo',
    'Trinidad and Tobago', 'Tunisia', 'Turkey', 'Turkmenistan', 'Uganda', 'Ukraine',
    'United Arab Emirates', 'United Kingdom', 'United States', 'Uruguay', 'Uzbekistan',
    'Venezuela', 'Vietnam', 'Yemen', 'Zambia', 'Zimbabwe',
]

# India first (overwhelming majority of guests), then the rest alphabetically.
COUNTRIES = [('India', 'India')] + [(c, c) for c in sorted(_OTHER_COUNTRIES)]

# Nepali and Bhutanese nationals travel visa-free under bilateral treaties and
# are legally exempt from FRRO/Form C registration, so they skip the
# passport/visa wizard even though they are technically foreign nationals.
EXEMPT_NATIONALITIES = {'Nepal', 'Bhutan'}

# Form C field 15 ("Type of visa") has no enumerated checklist on the form
# itself (unlike field 23) — these are suggestions for a <datalist>, not a
# hard ChoiceField.
VISA_TYPE_SUGGESTIONS = [
    'Tourist', 'Business', 'Employment', 'Student', 'Medical', 'Conference',
    'Transit', 'e-Visa', 'Entry (X)', 'Others',
]

# Verbatim reproduction of Form C field 23's own numbered checklist — do not
# reword or reorder, this must match the government form exactly.
PURPOSE_OF_VISIT_C_FORM_CHOICES = [
    ('business', '1. Business'),
    ('transit', '2. Transit'),
    ('official', '3. Official'),
    ('employment', '4. Employment'),
    ('education', '5. Education'),
    ('conference', '6. Conference'),
    ('visit_friends_relatives', '7. Visit friends/relatives'),
    ('medical_health', '8. Medical/Health'),
    ('religious_pilgrimage', '9. Religious pilgrimage'),
    ('leisure_holiday', '10. Leisure/Holiday'),
    ('sports', '11. Sports'),
    ('others', '12. Others'),
]
