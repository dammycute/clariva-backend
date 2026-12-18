"""Exam syllabuses: the sections and topics that questions are tagged with.

A question's `topic` is one of the topic names below. The topic filter shows them grouped by section, in
syllabus order. Source for WAEC Mathematics: the WAEC Mathematics syllabus (sections A to I).
"""

SYLLABUS = {
    ('waec', 'Mathematics'): [
        ('Number and numeration', [
            'Number bases', 'Modular arithmetic', 'Fractions, decimals and approximations', 'Indices',
            'Logarithms', 'Sequence and series', 'Sets', 'Logical reasoning', 'Surds',
            'Matrices and determinants', 'Ratio, proportions and rates', 'Percentages', 'Financial arithmetic',
            'Variation',
        ]),
        ('Algebraic processes', [
            'Algebraic expressions', 'Expansion and factorisation', 'Linear equations',
            'Change of subject of a formula', 'Quadratic equations', 'Graphs of linear and quadratic functions',
            'Linear inequalities', 'Algebraic fractions', 'Functions and relations',
        ]),
        ('Mensuration', ['Lengths and perimeters', 'Areas', 'Volumes']),
        ('Plane geometry', [
            'Angles', 'Angles and intercepts on parallel lines', 'Triangles and polygons', 'Circles',
            'Construction', 'Loci',
        ]),
        ('Coordinate geometry', ['Coordinate geometry of straight lines']),
        ('Trigonometry', ['Sine, cosine and tangent', 'Angles of elevation and depression', 'Bearings']),
        ('Introductory calculus', ['Differentiation and integration']),
        ('Statistics and probability', ['Statistics', 'Probability']),
        ('Vectors and transformation', ['Vectors in a plane', 'Transformations']),
    ],
    # WAEC English Language, objective papers: lexis and structure, the gap-fill passage, and oral English.
    ('waec', 'English Language'): [
        ('Lexis and structure', ['Synonyms', 'Antonyms', 'Sentence completion', 'Interpretation']),
        ('Reading', ['Gap-filling passages']),
        ('Oral English', ['Vowel sounds', 'Consonant sounds', 'Rhymes', 'Word stress', 'Emphatic stress']),
    ],
    # WAEC Economics: the syllabus's 25 topics, grouped into six sections.
    ('waec', 'Economics'): [
        ('Basic concepts', ['Scope of economics', 'Factors of production', 'Economic systems',
                            'Tools of economic analysis']),
        ('Prices and markets', ['Demand', 'Supply', 'Consumer behaviour', 'Price determination']),
        ('Production and firms', ['Theory of production', 'Cost and revenue', 'Market structures',
                                  'Business organisations', 'Distributive trade']),
        ('Population, labour and sectors', ['Population', 'Labour market', 'Agriculture', 'Industrialisation',
                                            'Natural resources']),
        ('Money and government', ['National income', 'Money and inflation', 'Financial institutions',
                                  'Public finance']),
        ('Development and trade', ['Development and planning', 'International trade', 'Economic integration',
                                   'International organisations']),
    ],
    # WAEC Government: the syllabus's three parts, with the political process split out of part one.
    ('waec', 'Government'): [
        ('Elements of government', ['Basic concepts', 'Forms of government', 'Systems of government',
                                    'Constitutions', 'Organs of government', 'Citizenship and rights']),
        ('The political process', ['Political parties and pressure groups', 'Elections and electoral systems',
                                   'Public opinion and the media', 'Public administration', 'Local government']),
        ('Political development in Nigeria and West Africa', ['Pre-colonial political systems',
                                                              'Colonial administration',
                                                              'Nationalism and independence',
                                                              'Constitutional development', 'Military rule']),
        ('Foreign policy and international organisations', ['Foreign policy', 'International organisations']),
    ],
    # WAEC Geography: practical, physical, human and economic, and regional geography.
    ('waec', 'Geography'): [
        ('Practical geography', ['Map reading', 'Statistical maps and diagrams', 'GIS and fieldwork']),
        ('Physical geography', ['The earth and the solar system', 'Rocks and earth movements',
                                'Landforms and processes', 'Weathering and soils', 'Oceans and water',
                                'Weather and climate', 'Vegetation', 'Environment and ecosystems']),
        ('Human and economic geography', ['Population', 'Settlement', 'Agriculture, forestry and fishing',
                                          'Minerals and energy', 'Manufacturing industry',
                                          'Transport and communication', 'Trade and tourism']),
        ('Regional geography', ['West Africa and ECOWAS', 'World regional geography']),
    ],
}


from .syllabus_subjects import SYLLABUS_MORE  # noqa: E402

SYLLABUS.update(SYLLABUS_MORE)


def sections(exam, subject):
    """[(section, [topics])] for an exam subject, or [] when it has no syllabus here."""
    return SYLLABUS.get((exam, subject), [])


def topics_of(exam, subject):
    return [t for _, ts in sections(exam, subject) for t in ts]


def section_topics(exam, subject, section):
    return dict(sections(exam, subject)).get(section, [])


OTHER = 'Other topics'


def section_of(exam, subject, topic):
    """The syllabus section a topic sits in; OTHER for a topic the syllabus here does not list."""
    for section, topics in sections(exam, subject):
        if topic in topics:
            return section
    return OTHER


def grouped(exam, subject, counts):
    """counts {topic: questions} -> [{section, questions, topics: [{topic, questions}]}] in syllabus order.

    Topics with no questions are left out; topics the syllabus does not list go last under OTHER."""
    order = topics_of(exam, subject)
    result = {}
    for topic in sorted(counts, key=lambda t: (t not in order, order.index(t) if t in order else 0, t)):
        section = section_of(exam, subject, topic)
        group = result.setdefault(section, {'section': section, 'questions': 0, 'topics': []})
        group['questions'] += counts[topic]
        group['topics'].append({'topic': topic, 'questions': counts[topic]})
    return list(result.values())
